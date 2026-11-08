"""Command dispatch: turns a parsed command into the bytes of its reply."""

from collections.abc import Callable

from mini_redis.resp import bulk_string, error_reply, simple_string

Handler = Callable[[list[bytes]], bytes]

# Like real Redis, never echo an unbounded amount of client data back.
MAX_ECHOED_LENGTH = 128


def _echo(data: bytes) -> str:
    return data[:MAX_ECHOED_LENGTH].decode(errors="replace")


def ping(args: list[bytes]) -> bytes:
    r"""PING replies PONG, or echoes its one argument back.

    >>> ping([])
    b'+PONG\r\n'
    >>> ping([b"hello"])
    b'$5\r\nhello\r\n'
    >>> ping([b"a", b"b"])
    b"-ERR wrong number of arguments for 'ping' command\r\n"
    """
    if len(args) > 1:
        return error_reply(f"wrong number of arguments for 'ping' command")
    if args:
        return bulk_string(args[0])
    return simple_string("PONG")


HANDLERS: dict[bytes, Handler] = {
    b"PING": ping,
}


def unknown_command(command: list[bytes]) -> bytes:
    r"""Same wording as real Redis, which also shows the arguments it was given.

    >>> unknown_command([b"FOO"])
    b"-ERR unknown command 'FOO'\r\n"
    >>> unknown_command([b"FOO", b"a", b"bb"])
    b"-ERR unknown command 'FOO', with args beginning with: 'a' 'bb' \r\n"
    """
    name, *args = command
    message = f"unknown command '{_echo(name)}'"
    if args:
        shown = "".join(f"'{_echo(arg)}' " for arg in args)[:MAX_ECHOED_LENGTH]
        message += f", with args beginning with: {shown}"
    return error_reply(message)


def execute(command: list[bytes]) -> bytes:
    r"""Run one command and return the bytes of its reply.

    The name is case-insensitive. The command must not be empty: read_command
    returns [] for `*0`, and the server skips those instead of replying.

    >>> execute([b"ping"])
    b'+PONG\r\n'
    >>> execute([b"nope"])
    b"-ERR unknown command 'nope'\r\n"
    """
    name, *args = command
    handler = HANDLERS.get(name.upper())
    if handler is None:
        return unknown_command(command)
    return handler(args)
