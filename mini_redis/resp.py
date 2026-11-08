"""RESP2 encoder: builds the bytes sent back to clients."""

from collections.abc import Iterable

CRLF = b"\r\n"


def _single_line(text: str) -> bytes:
    """CR/LF would end the reply early, so replace them like real Redis does."""
    return text.replace("\r", " ").replace("\n", " ").encode()

def simple_string(text: str) -> bytes:
    return b"+" + _single_line(text) + CRLF

def error_reply(message: str, code: str = "ERR") -> bytes:
    return b"-" + _single_line(f"{code} {message}") + CRLF

def integer(number: int) -> bytes:
    return b":" + str(int(number)).encode() + CRLF

def bulk_string(data: bytes | None) -> bytes:
    """None encodes as the null bulk string, which differs from an empty one."""
    if data is None:
        return b"$-1" + CRLF
    return b"$" + str(len(data)).encode() + CRLF + data + CRLF

def array(encoded_items: Iterable[bytes]) -> bytes:
    """Takes items that are already RESP-encoded."""
    items = list(encoded_items)
    return b"*" + str(len(items)).encode() + CRLF + b"".join(items)
