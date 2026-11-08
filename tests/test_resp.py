import pytest

from mini_redis.resp import array, bulk_string, error_reply, integer, simple_string


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("OK", b"+OK\r\n"),
        ("PONG", b"+PONG\r\n"),
        ("", b"+\r\n"),
    ],
)
def test_simple_string(text, expected):
    assert simple_string(text) == expected


@pytest.mark.parametrize(
    ("message", "kwargs", "expected"),
    [
        ("unknown command", {}, b"-ERR unknown command\r\n"),
        ("bad type", {"code": "WRONGTYPE"}, b"-WRONGTYPE bad type\r\n"),
        # CR/LF would end the reply early and let input forge extra replies
        ("bad\r\n+OK", {}, b"-ERR bad  +OK\r\n"),
    ],
)
def test_error_reply(message, kwargs, expected):
    assert error_reply(message, **kwargs) == expected


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (0, b":0\r\n"),
        (42, b":42\r\n"),
        (-2, b":-2\r\n"),
        (9223372036854775807, b":9223372036854775807\r\n"),
        # bool is an int subclass, so `integer(key_existed)` type-checks but
        # str(True) would send the invalid reply ":True"
        (True, b":1\r\n"),
        (False, b":0\r\n"),
    ],
)
def test_integer(number, expected):
    assert integer(number) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"hello", b"$5\r\nhello\r\n"),
        (b"", b"$0\r\n\r\n"),  # empty string is not the same as null
        (None, b"$-1\r\n"),
        (b"a\r\nb\x00c", b"$6\r\na\r\nb\x00c\r\n"),  # binary-safe
    ],
)
def test_bulk_string(data, expected):
    assert bulk_string(data) == expected


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([], b"*0\r\n"),
        ([bulk_string(b"a")], b"*1\r\n$1\r\na\r\n"),
        (
            [bulk_string(b"a"), bulk_string(None), integer(1)],
            b"*3\r\n$1\r\na\r\n$-1\r\n:1\r\n",
        ),
    ],
)
def test_array(items, expected):
    assert array(items) == expected
