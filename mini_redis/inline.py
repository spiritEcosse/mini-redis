"""Inline commands: the plain-text form people type into nc or telnet.

`PING` and `SET k "hello world"` followed by a line end. Real Redis accepts
them next to RESP, and redis-benchmark sends some. The splitting rules are
Redis's own (its `sdssplitargs`), checked against a real server.
"""

import re
from typing import Final

from mini_redis.exceptions import ProtocolError

_SEPARATORS: Final = b" \t\r"  # \r: what is left of a CRLF line end
_HEX_DIGITS: Final = b"0123456789abcdefABCDEF"
_DOUBLE_QUOTE: Final = ord('"')
_SINGLE_QUOTE: Final = ord("'")
_BACKSLASH: Final = ord("\\")
# What a backslash plus this letter means inside double quotes.
_ESCAPES: Final = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("a"): 7}
_UNBALANCED: Final = "unbalanced quotes in request"
_WORD: Final = re.compile(rb"[^ \t\r]+")  # what is between separators, when nothing is quoted


def split_inline(line: bytes) -> list[bytes]:
    r"""Split one inline line (without its LF) into the arguments of a command.

    Arguments are separated by spaces and tabs. Quotes keep spaces inside an
    argument, and a quote may start in the middle of a word:

    >>> split_inline(b'SET greeting "hello world"')
    [b'SET', b'greeting', b'hello world']
    >>> split_inline(b'SET a x"y z"')
    [b'SET', b'a', b'xy z']

    A blank line is an empty command:

    >>> split_inline(b"  ")
    []

    A quote that never closes, or a closing quote glued to more text, is a
    protocol error:

    >>> split_inline(b'SET a "oops')
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: unbalanced quotes in request
    """
    if b'"' not in line and b"'" not in line:  # nothing to group or unescape: one C call does it
        return _WORD.findall(line)
    return _split_with_quotes(line)


def _split_with_quotes(line: bytes) -> list[bytes]:
    r"""The careful way: reads the line byte by byte, so it understands quotes and escapes.

    >>> _split_with_quotes(b"SET a b")
    [b'SET', b'a', b'b']
    """
    arguments: list[bytes] = []
    position = 0
    while True:
        position = _skip_separators(line, position)
        if position >= len(line):
            return arguments
        argument, position = _read_word(line, position)
        arguments.append(argument)


def _skip_separators(line: bytes, position: int) -> int:
    """The position of the next byte that is not a separator.

    >>> _skip_separators(b"  a", 0)
    2
    """
    while position < len(line) and line[position] in _SEPARATORS:
        position += 1
    return position


def _read_word(line: bytes, position: int) -> tuple[bytes, int]:
    """Read one argument starting at `position`; return it and where it ended.

    >>> _read_word(b'ab"c d"e f', 0)
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: unbalanced quotes in request
    >>> _read_word(b'ab"c d" f', 0)
    (b'abc d', 7)
    """
    word = b""
    while position < len(line) and line[position] not in _SEPARATORS:
        char = line[position]
        if char == _DOUBLE_QUOTE:
            piece, position = _read_double_quoted(line, position + 1)
        elif char == _SINGLE_QUOTE:
            piece, position = _read_single_quoted(line, position + 1)
        else:
            piece, position = bytes([char]), position + 1
        word += piece
    return word, position


def _require_boundary(line: bytes, position: int) -> None:
    """A closing quote is followed by the end of the line or a separator.

    >>> _require_boundary(b'"a" b', 3)
    >>> _require_boundary(b'"a"b', 3)
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.ProtocolError: unbalanced quotes in request
    """
    if position < len(line) and line[position] not in _SEPARATORS:
        raise ProtocolError(_UNBALANCED)


def _is_hex_pair(two: bytes) -> bool:
    return len(two) == 2 and all(digit in _HEX_DIGITS for digit in two)


def _read_double_quoted(line: bytes, position: int) -> tuple[bytes, int]:
    r"""Read up to the closing double quote; `position` is just after the opening one.

    Understands \n \r \t \b \a and \xHH; any other escaped byte stands for itself.

    >>> _read_double_quoted(b'a\\x41\\tb" rest', 0)
    (b'aA\tb', 9)
    """
    result = b""
    while position < len(line):
        char = line[position]
        if (
            char == _BACKSLASH
            and line[position + 1 : position + 2] == b"x"
            and _is_hex_pair(line[position + 2 : position + 4])
        ):
            result += bytes([int(line[position + 2 : position + 4], 16)])
            position += 4
        elif char == _BACKSLASH and position + 1 < len(line):
            escaped = line[position + 1]
            result += bytes([_ESCAPES.get(escaped, escaped)])
            position += 2
        elif char == _DOUBLE_QUOTE:
            _require_boundary(line, position + 1)
            return result, position + 1
        else:
            result += bytes([char])
            position += 1
    raise ProtocolError(_UNBALANCED)


def _read_single_quoted(line: bytes, position: int) -> tuple[bytes, int]:
    r"""Read up to the closing single quote. Everything is literal except \'.

    >>> _read_single_quoted(b"it\\'s\\n' rest", 0)
    (b"it's\\n", 8)
    """
    result = b""
    while position < len(line):
        char = line[position]
        if char == _BACKSLASH and line[position + 1 : position + 2] == b"'":
            result += b"'"
            position += 2
        elif char == _SINGLE_QUOTE:
            _require_boundary(line, position + 1)
            return result, position + 1
        else:
            result += bytes([char])
            position += 1
    raise ProtocolError(_UNBALANCED)
