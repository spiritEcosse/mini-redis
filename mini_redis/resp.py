"""RESP2 encoder: builds the replies sent to clients."""

from collections.abc import Iterable
from typing import Final, NewType

CRLF: Final = b"\r\n"

# Bytes that are already RESP-encoded. Only the encoders below create one, so the
# type checker rejects raw bytes (say, a stored value) where a reply is expected,
# for example as an item of `array`.
Reply = NewType("Reply", bytes)


def _single_line(text: str) -> bytes:
    r"""CR/LF would end the reply early, so replace them like real Redis does.

    >>> _single_line("ERR bad\r\n+OK")
    b'ERR bad  +OK'
    """
    return text.replace("\r", " ").replace("\n", " ").encode()


def simple_string(text: str) -> Reply:
    r"""Encode a short status reply such as +OK or +PONG.

    >>> simple_string("OK")
    b'+OK\r\n'
    """
    return Reply(b"+" + _single_line(text) + CRLF)


def error_reply(message: str, code: str = "ERR") -> Reply:
    r"""Encode an error reply; the code defaults to ERR.

    >>> error_reply("unknown command 'FOO'")
    b"-ERR unknown command 'FOO'\r\n"
    >>> error_reply("wrong kind of value", code="WRONGTYPE")
    b'-WRONGTYPE wrong kind of value\r\n'
    """
    return Reply(b"-" + _single_line(f"{code} {message}") + CRLF)


def integer(number: int) -> Reply:
    r"""Encode an integer reply.

    >>> integer(42)
    b':42\r\n'
    >>> integer(-2)
    b':-2\r\n'

    A bool is an int, so a handler can pass a yes/no result straight in
    (without int() it would be sent as the invalid reply ":True"):

    >>> integer(True)
    b':1\r\n'
    """
    return Reply(b":" + str(int(number)).encode() + CRLF)


def bulk_string(data: bytes | None) -> Reply:
    r"""None encodes as the null bulk string, which differs from an empty one.

    A bulk string is its length, then the raw bytes:

    >>> bulk_string(b"hello")
    b'$5\r\nhello\r\n'
    >>> bulk_string(b"")
    b'$0\r\n\r\n'
    >>> bulk_string(None)
    b'$-1\r\n'

    The length is a byte count, so CRLF and NUL inside the data are fine:

    >>> bulk_string(b"a\r\nb")
    b'$4\r\na\r\nb\r\n'
    """
    if data is None:
        return Reply(b"$-1" + CRLF)
    return Reply(b"$" + str(len(data)).encode() + CRLF + data + CRLF)


def array(encoded_items: Iterable[Reply]) -> Reply:
    r"""Takes items that are already RESP-encoded.

    >>> array([bulk_string(b"a"), integer(1)])
    b'*2\r\n$1\r\na\r\n:1\r\n'
    >>> array([])
    b'*0\r\n'
    """
    items = list(encoded_items)
    return Reply(b"*" + str(len(items)).encode() + CRLF + b"".join(items))
