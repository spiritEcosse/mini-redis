"""Splitting an inline command line into arguments, with the quoting rules of Redis.

Every expectation here was checked against a real redis-server.
"""

import random

import pytest

from mini_redis.exceptions import ProtocolError
from mini_redis.inline import _split_with_quotes, split_inline


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (b"PING", [b"PING"]),
        (b"PING hello", [b"PING", b"hello"]),
        (b"  SET   a\tb  ", [b"SET", b"a", b"b"]),  # runs of spaces and tabs separate
        (b"PING\r", [b"PING"]),  # what is left of a CRLF line end
        (b"", []),
        (b"   ", []),
        (b"SET a b\x0bc", [b"SET", b"a", b"b\x0bc"]),  # vertical tab and form feed are data
        (b'PING "a b" ', [b"PING", b"a b"]),
        (b'SET "k k" v', [b"SET", b"k k", b"v"]),
        (b'SET a ""', [b"SET", b"a", b""]),  # an empty argument
        (b'SET a x"y z"', [b"SET", b"a", b"xy z"]),  # a quote may start in the middle of a word
    ],
)
def test_arguments_are_separated_by_whitespace_and_quotes_group_them(line, expected):
    assert split_inline(line) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (rb'"x\x41y"', b"xAy"),  # \xHH is a byte given in hex
        (rb'"\x41\x42"', b"AB"),
        (rb'"tab\there"', b"tab\there"),
        (rb'"\n\r\b\a"', b"\n\r\x08\x07"),
        (rb'"q\"q"', b'q"q'),
        (rb'"a\\b"', b"a\\b"),
        (rb'"\q"', b"q"),  # any other escaped character stands for itself
        (rb'"\X41"', b"X41"),  # only a lowercase x starts a hex escape
        (rb'"\xZZ"', b"xZZ"),  # ...and it needs two hex digits after it
        (rb'"\x4"', b"x4"),
        (rb'"\x4g"', b"x4g"),
        (rb"'it\'s'", b"it's"),  # in single quotes the only escape is \'
        (rb"'no\nescape'", b"no\\nescape"),
        (rb"'a\\b'", b"a\\\\b"),
    ],
)
def test_escapes_work_like_in_real_redis(text, expected):
    assert split_inline(b"SET a " + text) == [b"SET", b"a", expected]


@pytest.mark.parametrize(
    "line",
    [
        b'SET a "oops',
        b"SET a 'oops",
        b'SET a "x"y',  # a closing quote must be followed by whitespace or the end
        b"SET a 'x'y",
        b'SET a "a""b"',
        b'SET a x"y',
        b'SET a "x\\',  # a backslash with nothing after it
        b'SET a "x\\"',  # the backslash escapes the quote, so nothing closes the string
    ],
)
def test_unbalanced_quotes_are_a_protocol_error(line):
    with pytest.raises(ProtocolError) as error:
        split_inline(line)

    assert str(error.value) == "unbalanced quotes in request"


def test_a_closing_quote_may_be_followed_by_whitespace():
    assert split_inline(b'SET a "x" ') == [b"SET", b"a", b"x"]


@pytest.mark.parametrize("seed", range(300))
def test_a_line_without_quotes_is_split_the_same_by_the_quick_way_and_the_careful_way(seed):
    rng = random.Random(seed)
    alphabet = b"abcXYZ019 \t\r\\\x0b\x0c\x00\xff-_*$"  # separators, backslashes and odd bytes, no quotes
    line = bytes(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))

    assert split_inline(line) == _split_with_quotes(line)
