"""Command dispatch: turns a parsed command into the bytes of its reply."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from mini_redis.resp import Reply, array, bulk_string, error_reply, simple_string
from mini_redis.store import Store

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


def ping(store: Store, args: list[bytes]) -> Reply:
    r"""PING replies PONG, or echoes its one argument back.

    >>> ping(Store(), [])
    b'+PONG\r\n'
    >>> ping(Store(), [b"hello"])
    b'$5\r\nhello\r\n'
    """
    if args:
        return bulk_string(args[0])
    return simple_string("PONG")


def command_stub(store: Store, args: list[bytes]) -> Reply:
    r"""COMMAND (also `COMMAND DOCS`) answers with an empty list of commands.

    redis-cli asks for this on startup to build its hints and accepts an empty
    answer; it just shows no hints.

    >>> command_stub(Store(), [b"DOCS"])
    b'*0\r\n'
    """
    return array([])


def set_value(store: Store, args: list[bytes]) -> Reply:
    r"""SET key value stores the value and replies OK.

    >>> store = Store()
    >>> set_value(store, [b"k", b"v"])
    b'+OK\r\n'
    >>> store.get(b"k")
    b'v'
    """
    key, value = args
    store.set(key, value)
    return simple_string("OK")


def get_value(store: Store, args: list[bytes]) -> Reply:
    r"""GET key replies with the value, or the null bulk string if there is none.

    >>> store = Store()
    >>> get_value(store, [b"k"])
    b'$-1\r\n'
    >>> store.set(b"k", b"v")
    >>> get_value(store, [b"k"])
    b'$1\r\nv\r\n'
    """
    (key,) = args
    return bulk_string(store.get(key))


COMMANDS: dict[bytes, CommandSpec] = {
    b"PING": CommandSpec(ping, max_args=1),
    b"COMMAND": CommandSpec(command_stub),
    b"SET": CommandSpec(set_value, min_args=2, max_args=2),
    b"GET": CommandSpec(get_value, min_args=1, max_args=1),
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
    if len(args) < spec.min_args or (spec.max_args is not None and len(args) > spec.max_args):
        return error_reply(f"wrong number of arguments for '{key.decode().lower()}' command")
    try:
        return spec.handler(store, args)
    except Exception:
        # A bug in one handler must not drop the client's connection. The detail
        # goes to the server log, not to the client.
        logger.exception("command %r failed", key)
        return error_reply("internal error")
