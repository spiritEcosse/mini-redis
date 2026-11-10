"""RESP2 parser: reads the commands that clients send."""

import asyncio
from typing import Final, NamedTuple

from mini_redis.exceptions import ProtocolError
from mini_redis.inline import split_inline
from mini_redis.resp import CRLF

MAX_ARGUMENTS: Final = 1024 * 1024
# Deliberately not Final: tests lower it with monkeypatch to exercise the cap.
MAX_COMMAND_BYTES = 64 * 1024 * 1024  # total payload bytes in one command
MAX_LENGTH_DIGITS: Final = 10  # enough for both limits, and keeps int() cheap


class _Header(NamedTuple):
    """A kind of length header: its first byte, and what to tell a client that gets it wrong.

    The wording is real Redis's, since it ends up in `-ERR Protocol error: ...`.
    """

    prefix: bytes
    invalid: str
    too_long: str


ARRAY_HEADER: Final = _Header(b"*", "invalid multibulk length", "too big mbulk count string")
BULK_HEADER: Final = _Header(b"$", "invalid bulk length", "too big bulk count string")


async def _read_line(reader: asyncio.StreamReader, too_long: str) -> bytes:
    r"""Read up to the next CRLF and return the line without it.

    >>> async def demo():
    ...     reader = asyncio.StreamReader()
    ...     reader.feed_data(b"*3\r\n$3\r\n")
    ...     return await _read_line(reader, "line too long")
    >>> asyncio.run(demo())
    b'*3'
    """
    try:
        line = await reader.readuntil(CRLF)
    except asyncio.LimitOverrunError:
        raise ProtocolError(too_long) from None
    return line[: -len(CRLF)]


def _parse_length(digits: bytes, maximum: int, error: str) -> int:
    """Turn the digits of a header (the 3 in '*3') into an int, or raise ProtocolError(error).

    >>> _parse_length(b"3", 10, "invalid length")
    3

    Anything but plain ASCII digits is rejected, even what int() would accept:

    >>> _parse_length(b"+3", 10, "invalid length")
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: invalid length

    So is a number above the allowed maximum:

    >>> _parse_length(b"11", 10, "invalid length")
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: invalid length
    """
    # isdigit() on bytes is ASCII-only, unlike int() which also takes "+1", " 1", "1_0"
    if not digits.isdigit() or len(digits) > MAX_LENGTH_DIGITS or int(digits) > maximum:
        raise ProtocolError(error)
    return int(digits)


async def _read_length(
    reader: asyncio.StreamReader, header: _Header, maximum: int, null: bool = False
) -> int:
    r"""Read a header line such as '*3' or '$5' and return its number.

    >>> async def demo(data):
    ...     reader = asyncio.StreamReader()
    ...     reader.feed_data(data)
    ...     return await _read_length(reader, ARRAY_HEADER, 10)
    >>> asyncio.run(demo(b"*3\r\n"))
    3

    The first byte must be the expected prefix:

    >>> asyncio.run(demo(b"$3\r\n"))
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: expected '*', got '$'

    With `null`, a negative length (a null array, like -1) is read as 0, an empty one:

    >>> async def demo_null(data):
    ...     reader = asyncio.StreamReader()
    ...     reader.feed_data(data)
    ...     return await _read_length(reader, ARRAY_HEADER, 10, null=True)
    >>> asyncio.run(demo_null(b"*-1\r\n"))
    0
    """
    prefix = await reader.readexactly(1)
    if prefix != header.prefix:
        raise ProtocolError(_expected(header, prefix))
    return _length_from(await _read_line(reader, header.too_long), header, maximum, null)


def _expected(header: _Header, got: bytes) -> str:
    """The message for a header that starts with the wrong byte.

    >>> _expected(BULK_HEADER, b"f")
    "expected '$', got 'f'"
    """
    return f"expected {header.prefix.decode()!r}, got {got.decode(errors='replace')!r}"


def _length_from(digits: bytes, header: _Header, maximum: int, null: bool) -> int:
    """The number in a header whose prefix byte is already read.

    >>> _length_from(b"12", ARRAY_HEADER, 100, null=False)
    12
    """
    if null and digits[:1] == b"-":
        magnitude = digits[1:]
        if magnitude.isdigit() and len(magnitude) <= MAX_LENGTH_DIGITS:
            return 0
    return _parse_length(digits, maximum, header.invalid)


async def _read_bulk_string(reader: asyncio.StreamReader, max_length: int) -> bytes:
    r"""Read one '$<length>' header and its payload, and return the payload.

    >>> async def demo(data):
    ...     reader = asyncio.StreamReader()
    ...     reader.feed_data(data)
    ...     return await _read_bulk_string(reader, 100)
    >>> asyncio.run(demo(b"$5\r\nhello\r\n"))
    b'hello'

    The payload is read by its declared length, so CRLF inside it is data:

    >>> asyncio.run(demo(b"$4\r\na\r\nb\r\n"))
    b'a\r\nb'

    A payload not followed by CRLF means client and server disagree about
    where the value ends (here 3 bytes were declared and 5 sent):

    >>> asyncio.run(demo(b"$3\r\nabcde\r\n"))
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: bulk string is not terminated by CRLF
    """
    length = await _read_length(reader, BULK_HEADER, max_length)
    payload = await reader.readexactly(length + len(CRLF))
    if not payload.endswith(CRLF):
        raise ProtocolError("bulk string is not terminated by CRLF")
    return payload[: -len(CRLF)]


async def _read_inline(reader: asyncio.StreamReader, first: bytes) -> list[bytes]:
    r"""Read the rest of an inline line (its first byte is already read) and split it.

    >>> async def demo(data):
    ...     reader = asyncio.StreamReader()
    ...     reader.feed_data(data)
    ...     first = await reader.readexactly(1)
    ...     return await _read_inline(reader, first)
    >>> asyncio.run(demo(b"PING hello\r\n"))
    [b'PING', b'hello']
    >>> asyncio.run(demo(b"\n"))
    []
    """
    if first == b"\n":  # a blank line
        return []
    try:
        rest = await reader.readuntil(b"\n")
    except asyncio.LimitOverrunError:
        raise ProtocolError("too big inline request") from None
    return split_inline(first + rest[:-1])


async def read_command(reader: asyncio.StreamReader) -> list[bytes] | None:
    r"""Read one command and return its arguments.

    A command is an array of bulk strings, or an inline line such as `PING`
    (what a person types into nc). A line that does not start with `*` is inline.

    Returns None once the client has disconnected. A command cut off by the
    disconnect is dropped, since nothing could be answered anyway.

    This is what `redis-cli SET k v` sends. The second call finds the stream
    closed:

    >>> async def demo(data):
    ...     reader = asyncio.StreamReader()
    ...     reader.feed_data(data)
    ...     reader.feed_eof()
    ...     return [await read_command(reader), await read_command(reader)]
    >>> asyncio.run(demo(b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n"))
    [[b'SET', b'k', b'v'], None]

    A command cut off midway is dropped as well:

    >>> asyncio.run(demo(b"*2\r\n$3\r\nGET\r\n$5\r\nab"))
    [None, None]

    An inline command works the same way:

    >>> asyncio.run(demo(b"PING\r\n"))
    [[b'PING'], None]
    """
    try:
        first = await reader.readexactly(1)
        if first != ARRAY_HEADER.prefix:
            return await _read_inline(reader, first)
        count = _length_from(
            await _read_line(reader, ARRAY_HEADER.too_long), ARRAY_HEADER, MAX_ARGUMENTS, null=True
        )
        arguments = []
        remaining = MAX_COMMAND_BYTES
        for _ in range(count):
            argument = await _read_bulk_string(reader, remaining)
            remaining -= len(argument)
            arguments.append(argument)
        return arguments
    except asyncio.IncompleteReadError:
        return None
