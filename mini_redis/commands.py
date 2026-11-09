"""Command dispatch: turns a parsed command into the bytes of its reply."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from mini_redis.exceptions import CommandError
from mini_redis.requests import (
    CommandInfoRequest,
    DelRequest,
    ExpireRequest,
    GetRequest,
    IncrRequest,
    Int64,
    LpushRequest,
    LrangeRequest,
    PingRequest,
    SetRequest,
    TtlRequest,
)
from mini_redis.resp import (
    Reply,
    array,
    bulk_string,
    error_reply,
    integer,
    simple_string,
)
from mini_redis.store import Store, Ttl

# A handler gets the store and the arguments after the command name.
Handler = Callable[[Store, list[bytes]], Reply]

logger = logging.getLogger("mini_redis")

# Like real Redis, never echo an unbounded amount of client data back.
MAX_ECHOED_LENGTH: Final = 128


@dataclass(frozen=True)
class CommandSpec:
    """A handler plus how many arguments (after the command name) it accepts.

    Invariant: 0 <= min_args <= max_args (when there is a max_args).

    >>> CommandSpec(print, min_args=3, max_args=1)
    Traceback (most recent call last):
        ...
    ValueError: impossible argument counts: min_args=3, max_args=1
    """

    handler: Handler
    min_args: int = 0
    max_args: int | None = None  # None means no upper limit

    def __post_init__(self) -> None:
        if self.min_args < 0 or (self.max_args is not None and self.max_args < self.min_args):
            raise ValueError(
                f"impossible argument counts: min_args={self.min_args}, max_args={self.max_args}"
            )

    def accepts(self, count: int) -> bool:
        """Is this many arguments (after the command name) within the bounds?

        >>> spec = CommandSpec(print, min_args=1, max_args=2)
        >>> [spec.accepts(count) for count in (0, 1, 2, 3)]
        [False, True, True, False]
        """
        return count >= self.min_args and (self.max_args is None or count <= self.max_args)


def _echo(data: bytes, limit: int = MAX_ECHOED_LENGTH) -> str:
    return data[:limit].decode(errors="replace")


def _quoted_arguments(args: list[bytes]) -> str:
    r"""Quote arguments for an error message, stopping at MAX_ECHOED_LENGTH.

    Same rule as real Redis: each argument is cut to the room that is left and
    keeps its closing quote, and no more arguments are shown once it is full.

    >>> _quoted_arguments([b"a", b"bb"])
    "'a' 'bb' "
    >>> len(_quoted_arguments([b"x" * 300, b"never shown"]))
    131
    """
    shown = ""
    for arg in args:
        if len(shown) >= MAX_ECHOED_LENGTH:
            break
        shown += f"'{_echo(arg, MAX_ECHOED_LENGTH - len(shown))}' "
    return shown


def typed[Request](
    parse: Callable[[list[bytes]], Request],
    run: Callable[[Store, Request], Reply],
) -> Handler:
    r"""Join an argument parser to the handler that takes what it produces.

    >>> handler = typed(GetRequest.from_arguments, get_value)
    >>> handler(Store(), [b"k"])
    b'$-1\r\n'
    """

    def handler(store: Store, args: list[bytes]) -> Reply:
        return run(store, parse(args))

    return handler


def ping(store: Store, request: PingRequest) -> Reply:
    r"""PING replies PONG, or echoes its message back.

    >>> ping(Store(), PingRequest(None))
    b'+PONG\r\n'
    >>> ping(Store(), PingRequest(b"hello"))
    b'$5\r\nhello\r\n'
    """
    if request.message is not None:
        return bulk_string(request.message)
    return simple_string("PONG")


def command_stub(store: Store, request: CommandInfoRequest) -> Reply:
    r"""COMMAND (also `COMMAND DOCS`) answers with an empty list of commands.

    redis-cli asks for this on startup to build its hints and accepts an empty
    answer; it just shows no hints.

    >>> command_stub(Store(), CommandInfoRequest())
    b'*0\r\n'
    """
    return array([])


def set_value(store: Store, request: SetRequest) -> Reply:
    r"""SET key value [EX seconds] stores the value and replies OK.

    >>> store = Store()
    >>> set_value(store, SetRequest(b"k", b"v"))
    b'+OK\r\n'
    >>> store.get(b"k")
    b'v'
    """
    store.set(request.key, request.value, expire_in=request.expire_in)
    return simple_string("OK")


def get_value(store: Store, request: GetRequest) -> Reply:
    r"""GET key replies with the value, or the null bulk string if there is none.

    >>> store = Store()
    >>> get_value(store, GetRequest(b"k"))
    b'$-1\r\n'
    >>> store.set(b"k", b"v")
    >>> get_value(store, GetRequest(b"k"))
    b'$1\r\nv\r\n'
    """
    return bulk_string(store.get(request.key))


def del_keys(store: Store, request: DelRequest) -> Reply:
    r"""DEL key [key ...] replies with how many of the keys existed.

    A key named twice is only there to remove once, so it counts once.

    >>> store = Store()
    >>> store.set(b"a", b"1")
    >>> del_keys(store, DelRequest((b"a", b"a", b"missing")))
    b':1\r\n'
    """
    return integer(sum(store.delete(key) for key in request.keys))


def incr_value(store: Store, request: IncrRequest) -> Reply:
    r"""INCR key adds 1 to the number stored at the key and replies with the result.

    A missing key counts as 0. Whether the stored text is a number can only be
    known from the data, so this check lives here and not in the request.

    >>> store = Store()
    >>> incr_value(store, IncrRequest(b"n"))
    b':1\r\n'
    >>> incr_value(store, IncrRequest(b"n"))
    b':2\r\n'
    """
    stored = store.get(request.key)
    number = 0 if stored is None else Int64.parse(stored)
    if number == Int64.MAX:
        raise CommandError("increment or decrement would overflow")
    store.update(request.key, b"%d" % (number + 1))
    return integer(number + 1)


def lpush_values(store: Store, request: LpushRequest) -> Reply:
    r"""LPUSH key value [value ...] puts the values in front of the list at the key.

    Replies with the length of the list. The last value ends up first.

    >>> store = Store()
    >>> lpush_values(store, LpushRequest(b"k", (b"a", b"b")))
    b':2\r\n'
    >>> store.get_list(b"k")
    (b'b', b'a')
    """
    return integer(store.push_left(request.key, request.values))


def lrange_values(store: Store, request: LrangeRequest) -> Reply:
    r"""LRANGE key start stop replies with the elements in that range, as an array.

    >>> store = Store()
    >>> lrange_values(store, LrangeRequest(b"k", 0, -1))
    b'*0\r\n'
    >>> store.push_left(b"k", (b"b", b"a"))
    2
    >>> lrange_values(store, LrangeRequest(b"k", 0, -1))
    b'*2\r\n$1\r\na\r\n$1\r\nb\r\n'
    """
    return array(bulk_string(item) for item in store.list_range(request.key, request.start, request.stop))


def expire_key(store: Store, request: ExpireRequest) -> Reply:
    r"""EXPIRE key seconds replies 1 if the key existed and now has that deadline.

    >>> store = Store()
    >>> store.set(b"k", b"v")
    >>> expire_key(store, ExpireRequest(b"k", 30))
    b':1\r\n'
    >>> expire_key(store, ExpireRequest(b"nope", 30))
    b':0\r\n'
    """
    return integer(store.expire(request.key, request.seconds))


def ttl_of(store: Store, request: TtlRequest) -> Reply:
    r"""TTL key replies with the seconds left, -1 for no expiry, -2 for no such key.

    Redis rounds to the nearest second, halves up, so 9.5 seconds left reads 10.

    >>> store = Store()
    >>> ttl_of(store, TtlRequest(b"k"))
    b':-2\r\n'
    >>> store.set(b"k", b"v")
    >>> ttl_of(store, TtlRequest(b"k"))
    b':-1\r\n'
    """
    remaining = store.time_to_live(request.key)
    if remaining is Ttl.MISSING:
        return integer(-2)
    if remaining is Ttl.PERSISTENT:
        return integer(-1)
    return integer(int(remaining + 0.5))


COMMANDS: dict[bytes, CommandSpec] = {
    b"PING": CommandSpec(typed(PingRequest.from_arguments, ping), max_args=1),
    b"COMMAND": CommandSpec(typed(CommandInfoRequest.from_arguments, command_stub)),
    b"SET": CommandSpec(typed(SetRequest.from_arguments, set_value), min_args=2),
    b"GET": CommandSpec(typed(GetRequest.from_arguments, get_value), min_args=1, max_args=1),
    b"DEL": CommandSpec(typed(DelRequest.from_arguments, del_keys), min_args=1),
    b"INCR": CommandSpec(typed(IncrRequest.from_arguments, incr_value), min_args=1, max_args=1),
    b"LPUSH": CommandSpec(typed(LpushRequest.from_arguments, lpush_values), min_args=2),
    b"LRANGE": CommandSpec(typed(LrangeRequest.from_arguments, lrange_values), min_args=3, max_args=3),
    b"EXPIRE": CommandSpec(typed(ExpireRequest.from_arguments, expire_key), min_args=2, max_args=2),
    b"TTL": CommandSpec(typed(TtlRequest.from_arguments, ttl_of), min_args=1, max_args=1),
}


def unknown_command(command: list[bytes]) -> Reply:
    r"""Same wording as real Redis, which also shows the arguments it was given.

    >>> unknown_command([b"FOO"])
    b"-ERR unknown command 'FOO'\r\n"
    >>> unknown_command([b"FOO", b"a", b"bb"])
    b"-ERR unknown command 'FOO', with args beginning with: 'a' 'bb' \r\n"
    """
    name, *args = command
    message = f"unknown command '{_echo(name)}'"
    if args:
        message += f", with args beginning with: {_quoted_arguments(args)}"
    return error_reply(message)


def execute(store: Store, command: list[bytes]) -> Reply:
    r"""Run one command against the store and return the bytes of its reply.

    The name is case-insensitive. The argument count is checked before the
    handler runs. The command must not be empty: read_command returns [] for
    `*0`, and the server skips those instead of replying.

    >>> store = Store()
    >>> execute(store, [b"ping"])
    b'+PONG\r\n'
    >>> execute(store, [b"SET", b"k", b"v"])
    b'+OK\r\n'
    >>> execute(store, [b"get", b"k"])
    b'$1\r\nv\r\n'
    >>> execute(store, [b"PING", b"a", b"b"])
    b"-ERR wrong number of arguments for 'ping' command\r\n"
    >>> execute(store, [b"nope"])
    b"-ERR unknown command 'nope'\r\n"
    """
    name, *args = command
    key = name.upper()
    spec = COMMANDS.get(key)
    if spec is None:
        return unknown_command(command)
    if not spec.accepts(len(args)):
        return error_reply(f"wrong number of arguments for '{key.decode().lower()}' command")
    try:
        return spec.handler(store, args)
    except CommandError as error:
        return error_reply(str(error), code=error.code)
    except Exception:
        # A bug in one handler must not drop the client's connection. The detail
        # goes to the server log, not to the client.
        logger.exception("command %r failed", key)
        return error_reply("internal error")
