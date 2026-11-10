"""RESP2 parser: turns the bytes clients send into commands.

The parser does no I/O: bytes go in with `feed`, complete commands come out.
That keeps it testable without a socket or an event loop, and it lets the
server read a whole chunk with one await and answer every command in it.
"""

import re
from collections.abc import Iterator
from typing import Final, NamedTuple

from mini_redis.exceptions import ProtocolError
from mini_redis.inline import split_inline
from mini_redis.resp import CRLF

MAX_ARGUMENTS: Final = 1024 * 1024
# Deliberately not Final: tests lower it with monkeypatch to exercise the cap.
MAX_COMMAND_BYTES = 64 * 1024 * 1024  # total payload bytes in one command
MAX_LENGTH_DIGITS: Final = 10  # enough for both limits, and keeps int() cheap
MAX_LINE_BYTES: Final = 64 * 1024  # a header or an inline line longer than this is refused


class _Header(NamedTuple):
    """A kind of length header: its first byte, and what to tell a client that gets it wrong.

    The wording is real Redis's, since it ends up in `-ERR Protocol error: ...`.
    """

    prefix: bytes
    invalid: str
    too_long: str


ARRAY_HEADER: Final = _Header(b"*", "invalid multibulk length", "too big mbulk count string")
BULK_HEADER: Final = _Header(b"$", "invalid bulk length", "too big bulk count string")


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


def _expected(header: _Header, got: bytes) -> str:
    """The message for a header that starts with the wrong byte.

    >>> _expected(BULK_HEADER, b"f")
    "expected '$', got 'f'"
    """
    return f"expected {header.prefix.decode()!r}, got {got.decode(errors='replace')!r}"


def _length_from(digits: bytes, header: _Header, maximum: int, null: bool = False) -> int:
    """The number in a header whose prefix byte is already read.

    >>> _length_from(b"12", ARRAY_HEADER, 100)
    12

    With `null`, a negative length (a null array, like -1) is read as 0, an empty one:

    >>> _length_from(b"-1", ARRAY_HEADER, 100, null=True)
    0
    """
    if null and digits[:1] == b"-":
        magnitude = digits[1:]
        if magnitude.isdigit() and len(magnitude) <= MAX_LENGTH_DIGITS:
            return 0
    return _parse_length(digits, maximum, header.invalid)


_STAR: Final = ord("*")

# The quick way to read a whole, well-formed array of bulk strings: a regex finds and checks
# each header in one C call. Not Final: a test swaps them out to compare with the careful way.
_FAST_ARRAY = re.compile(rb"\*([0-9]{1,7})\r\n").match
_FAST_BULK = re.compile(rb"\$([0-9]{1,9})\r\n").match


class CommandParser:
    r"""Turns the bytes of one connection into commands, a chunk at a time.

    A command is an array of bulk strings (`*1\r\n$4\r\nPING\r\n`) or an inline
    line (`PING\r\n`). Bytes can arrive split anywhere; what is not a whole
    command yet is kept for the next `feed`.

    >>> parser = CommandParser()
    >>> list(parser.feed(b"*1\r\n$4\r\nPI"))
    []
    >>> list(parser.feed(b"NG\r\nPING hello\r\n"))
    [[b'PING'], [b'PING', b'hello']]

    A command may be empty (`*0`, or a blank inline line); the server ignores those.

    A malformed command raises ProtocolError, but only after the complete
    commands before it were returned. After that the parser must not be used
    again: the stream cannot be trusted to line up with commands any more.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._position = 0  # how much of the buffer is already turned into commands
        # The array command being read: what it holds so far, and what is still to come.
        self._arguments: list[bytes] = []
        self._remaining = 0
        self._budget = 0

    def feed(self, data: bytes) -> Iterator[list[bytes]]:
        """Add the bytes, and return the complete commands they finished, one by one.

        The bytes are added at once; the commands are found as the result is
        iterated, so iterate it to the end.
        """
        self._buffer += data
        return self._commands()

    def _commands(self) -> Iterator[list[bytes]]:
        try:
            while (command := self._next_command()) is not None:
                yield command
        finally:
            del self._buffer[: self._position]  # forget what was turned into commands
            self._position = 0

    def _next_command(self) -> list[bytes] | None:
        """The next complete command, or None when more bytes are needed."""
        if self._remaining == 0:
            if self._position >= len(self._buffer):
                return None
            if self._buffer[self._position] != _STAR:
                return self._inline_command()
            quick = self._whole_array_command()
            if quick is not None:
                return quick
            count = self._array_length()
            if count is None:
                return None
            if count == 0:
                return []
            self._arguments, self._remaining, self._budget = [], count, MAX_COMMAND_BYTES
        while self._remaining:
            argument = self._bulk_string()
            if argument is None:
                return None
            self._arguments.append(argument)
            self._budget -= len(argument)
            self._remaining -= 1
        command, self._arguments = self._arguments, []
        return command

    def _whole_array_command(self) -> list[bytes] | None:
        """Read the command at the current position if all of it is here and well formed.

        This is the quick way for the usual case. Anything else (a command that is
        cut off, an error, an empty array, a limit) returns None and nothing is
        consumed, so the careful way reads the same bytes and does the right thing.
        """
        buffer = self._buffer
        header = _FAST_ARRAY(buffer, self._position)
        if header is None:
            return None
        count = int(header[1])
        if count > MAX_ARGUMENTS:  # the careful way refuses it with the right message
            return None
        position, budget = header.end(), MAX_COMMAND_BYTES
        arguments: list[bytes] = []
        for _ in range(count):
            bulk = _FAST_BULK(buffer, position)
            if bulk is None:
                return None
            length = int(bulk[1])
            if length > budget:
                return None
            start = bulk.end()
            stop = start + length
            if buffer[stop : stop + 2] != CRLF:  # cut off, or not terminated: the careful way tells which
                return None
            arguments.append(bytes(buffer[start:stop]))
            budget -= length
            position = stop + 2
        self._position = position
        return arguments

    def _line_end(self, separator: bytes, too_long: str) -> int | None:
        """Where the line at the current position ends, or None if it is not complete yet."""
        end = self._buffer.find(separator, self._position)
        longest = len(self._buffer) - self._position if end == -1 else end - self._position
        if longest > MAX_LINE_BYTES:
            raise ProtocolError(too_long)
        return None if end == -1 else end

    def _inline_command(self) -> list[bytes] | None:
        end = self._line_end(b"\n", "too big inline request")
        if end is None:
            return None
        line = bytes(self._buffer[self._position : end])
        self._position = end + 1
        return split_inline(line)

    def _array_length(self) -> int | None:
        """Read an array header (`*3`), or return None if its line is not complete yet."""
        end = self._line_end(CRLF, ARRAY_HEADER.too_long)
        if end is None:
            return None
        digits = bytes(self._buffer[self._position + 1 : end])  # after the `*`
        count = _length_from(digits, ARRAY_HEADER, MAX_ARGUMENTS, null=True)
        self._position = end + len(CRLF)
        return count

    def _bulk_string(self) -> bytes | None:
        """Read one `$<length>` header and its payload, or None if they are not all here yet.

        Nothing is consumed until the whole value is there, so a big value that
        arrives in many pieces costs one look at its header per piece.
        """
        end = self._line_end(CRLF, BULK_HEADER.too_long)
        if end is None:
            return None
        buffer, start = self._buffer, self._position
        if buffer[start : start + 1] != BULK_HEADER.prefix:
            raise ProtocolError(_expected(BULK_HEADER, bytes(buffer[start : start + 1])))
        length = _length_from(bytes(buffer[start + 1 : end]), BULK_HEADER, self._budget)
        first, last = end + len(CRLF), end + len(CRLF) + length
        if len(buffer) < last + len(CRLF):
            return None
        if buffer[last : last + len(CRLF)] != CRLF:
            raise ProtocolError("bulk string is not terminated by CRLF")
        self._position = last + len(CRLF)
        return bytes(buffer[first:last])
