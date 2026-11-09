"""RESP2 parser: reads the commands that clients send."""

import asyncio
from typing import Final

from mini_redis.exceptions import ProtocolError
from mini_redis.resp import CRLF

MAX_ARGUMENTS: Final = 1024 * 1024
# Deliberately not Final: tests lower it with monkeypatch to exercise the cap.
MAX_COMMAND_BYTES = 64 * 1024 * 1024  # total payload bytes in one command
MAX_LENGTH_DIGITS: Final = 10  # enough for both limits, and keeps int() cheap


async def _read_line(reader: asyncio.StreamReader) -> bytes:
    r"""Read up to the next CRLF and return the line without it.

    >>> async def demo():
    ...     reader = asyncio.StreamReader()
    ...     reader.feed_data(b"*3\r\n$3\r\n")
    ...     return await _read_line(reader)
    >>> asyncio.run(demo())
    b'*3'
    """
    try:
        line = await reader.readuntil(CRLF)
    except asyncio.LimitOverrunError:
        raise ProtocolError("line too long") from None
    return line[: -len(CRLF)]


def _parse_length(digits: bytes, maximum: int) -> int:
    """Turn the digits of a header (the 3 in '*3') into an int.

    >>> _parse_length(b"3", 10)
    3

    Anything but plain ASCII digits is rejected, even what int() would accept:

    >>> _parse_length(b"+3", 10)
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: invalid length

    So is a number above the allowed maximum:

    >>> _parse_length(b"11", 10)
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: invalid length
    """
    # isdigit() on bytes is ASCII-only, unlike int() which also takes "+1", " 1", "1_0"
    if not digits.isdigit() or len(digits) > MAX_LENGTH_DIGITS or int(digits) > maximum:
        raise ProtocolError("invalid length")
    return int(digits)


async def _read_length(reader: asyncio.StreamReader, prefix: bytes, maximum: int) -> int:
    r"""Read a header line such as '*3' or '$5' and return its number.

    >>> async def demo(data):
    ...     reader = asyncio.StreamReader()
    ...     reader.feed_data(data)
    ...     return await _read_length(reader, b"*", 10)
    >>> asyncio.run(demo(b"*3\r\n"))
    3

    The first byte must be the expected prefix:

    >>> asyncio.run(demo(b"$3\r\n"))
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: expected '*', got b'$'
    """
    header = await _read_line(reader)
    if header[:1] != prefix:
        raise ProtocolError(f"expected {prefix.decode()!r}, got {header[:1]!r}")
    return _parse_length(header[1:], maximum)


async def _read_bulk_string(reader: asyncio.StreamReader,  max_length: int) -> bytes:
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
    length = await _read_length(reader, b"$", max_length)
    payload = await reader.readexactly(length + len(CRLF))
    if not payload.endswith(CRLF):
        raise ProtocolError("bulk string is not terminated by CRLF")
    return payload[: -len(CRLF)]


async def read_command(reader: asyncio.StreamReader) -> list[bytes] | None:
    r"""Read one command (an array of bulk strings) and return its arguments.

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
    """
    try:
        count = await _read_length(reader, b"*", MAX_ARGUMENTS)
        arguments = []
        remaining = MAX_COMMAND_BYTES
        for _ in range(count):
            argument = await _read_bulk_string(reader, remaining)
            remaining -= len(argument)
            arguments.append(argument)
        return arguments
    except asyncio.IncompleteReadError:
        return None
