"""Command arguments, checked once and turned into typed requests.

The RESP parser hands over a plain list of bytes. Each command has a request
dataclass that checks those arguments (counts aside, which the command table
does) and holds them in the right types. Handlers receive a request, so they
contain no argument checks, and a request that exists is always valid.

A bad argument raises CommandError, whose message becomes the `-ERR` reply.
"""

import re
from dataclasses import dataclass
from typing import Final, Self

from mini_redis.exceptions import CommandError

_SYNTAX_ERROR = "syntax error"


class Int64:
    """A signed 64-bit integer as Redis reads it from a command argument.

    Redis's number format is stricter than int(): no "+", no leading zeros, no
    spaces. Commands that take a number (SET EX, and later INCR, EXPIRE, LRANGE)
    parse it here, so they all give the same errors.
    """

    MIN: Final = -(2**63)
    MAX: Final = 2**63 - 1

    _FORMAT = re.compile(rb"0|-?[1-9][0-9]*")
    _ERROR = "value is not an integer or out of range"

    @classmethod
    def parse(cls, data: bytes) -> int:
        """Read the number, or raise CommandError.

        >>> Int64.parse(b"-12")
        -12
        >>> Int64.parse(b"+12")
        Traceback (most recent call last):
            ...
        mini_redis.exceptions.CommandError: value is not an integer or out of range
        """
        if cls._FORMAT.fullmatch(data) is None:
            raise CommandError(cls._ERROR)
        number = int(data)
        if not cls.MIN <= number <= cls.MAX:
            raise CommandError(cls._ERROR)
        return number


# Redis counts expiry in milliseconds in an int64, so more seconds than this overflow.
MAX_EXPIRE_SECONDS: Final = Int64.MAX // 1000


def _invalid_expire_time(command: str) -> CommandError:
    return CommandError(f"invalid expire time in '{command}' command")


@dataclass(frozen=True)
class PingRequest:
    """PING [message]

    >>> PingRequest.from_arguments([b"hi"])
    PingRequest(message=b'hi')
    >>> PingRequest.from_arguments([])
    PingRequest(message=None)
    """

    message: bytes | None

    @classmethod
    def from_arguments(cls, args: list[bytes]) -> Self:
        return cls(args[0] if args else None)


@dataclass(frozen=True)
class CommandInfoRequest:
    """COMMAND and its subcommands (DOCS, COUNT, ...) are all answered alike.

    >>> CommandInfoRequest.from_arguments([b"DOCS"])
    CommandInfoRequest()
    """

    @classmethod
    def from_arguments(cls, args: list[bytes]) -> Self:
        return cls()


@dataclass(frozen=True)
class _KeyRequest:
    """A command whose only argument is a key.

    Each command still gets its own subclass: they are different types on
    purpose, so the type checker rejects a parser paired with the wrong handler.
    """

    key: bytes

    @classmethod
    def from_arguments(cls, args: list[bytes]) -> Self:
        (key,) = args
        return cls(key)


class GetRequest(_KeyRequest):
    """GET key

    >>> GetRequest.from_arguments([b"k"])
    GetRequest(key=b'k')
    """


class TtlRequest(_KeyRequest):
    """TTL key

    >>> TtlRequest.from_arguments([b"k"])
    TtlRequest(key=b'k')
    """


class IncrRequest(_KeyRequest):
    """INCR key

    >>> IncrRequest.from_arguments([b"counter"])
    IncrRequest(key=b'counter')
    """


@dataclass(frozen=True)
class ExpireRequest:
    """EXPIRE key seconds

    Invariant: seconds is within +-MAX_EXPIRE_SECONDS. Zero and negative values
    are allowed, they mean "expire now", which removes the key.

    >>> ExpireRequest.from_arguments([b"k", b"30"])
    ExpireRequest(key=b'k', seconds=30)
    >>> ExpireRequest(b"k", MAX_EXPIRE_SECONDS + 1)
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.CommandError: invalid expire time in 'expire' command
    """

    key: bytes
    seconds: int

    def __post_init__(self) -> None:
        if not -MAX_EXPIRE_SECONDS <= self.seconds <= MAX_EXPIRE_SECONDS:
            raise _invalid_expire_time("expire")

    @classmethod
    def from_arguments(cls, args: list[bytes]) -> Self:
        key, seconds_text = args
        return cls(key, Int64.parse(seconds_text))


@dataclass(frozen=True)
class DelRequest:
    """DEL key [key ...]

    A tuple, so the request cannot be changed after it is built. The command
    table guarantees at least one key.

    >>> DelRequest.from_arguments([b"a", b"b"])
    DelRequest(keys=(b'a', b'b'))
    """

    keys: tuple[bytes, ...]

    @classmethod
    def from_arguments(cls, args: list[bytes]) -> Self:
        return cls(tuple(args))


@dataclass(frozen=True)
class LpushRequest:
    """LPUSH key value [value ...]

    A tuple, so the request cannot be changed after it is built. The command
    table guarantees at least one value.

    >>> LpushRequest.from_arguments([b"k", b"a", b"b"])
    LpushRequest(key=b'k', values=(b'a', b'b'))
    """

    key: bytes
    values: tuple[bytes, ...]

    @classmethod
    def from_arguments(cls, args: list[bytes]) -> Self:
        key, *values = args
        return cls(key, tuple(values))


@dataclass(frozen=True)
class LrangeRequest:
    """LRANGE key start stop

    The positions are plain integers: negative ones count from the end, and ones
    outside the list are fine, so there is nothing more to check.

    >>> LrangeRequest.from_arguments([b"k", b"0", b"-1"])
    LrangeRequest(key=b'k', start=0, stop=-1)
    """

    key: bytes
    start: int
    stop: int

    @classmethod
    def from_arguments(cls, args: list[bytes]) -> Self:
        key, start_text, stop_text = args
        return cls(key, Int64.parse(start_text), Int64.parse(stop_text))


@dataclass(frozen=True)
class SetRequest:
    """SET key value [EX seconds]

    Invariant: expire_in, when there is one, is between 1 and MAX_EXPIRE_SECONDS.

    >>> SetRequest.from_arguments([b"k", b"v", b"ex", b"10"])
    SetRequest(key=b'k', value=b'v', expire_in=10)
    >>> SetRequest(b"k", b"v", expire_in=0)
    Traceback (most recent call last):
        ...
    mini_redis.exceptions.CommandError: invalid expire time in 'set' command
    """

    key: bytes
    value: bytes
    expire_in: int | None = None  # seconds; None means the key never expires

    def __post_init__(self) -> None:
        if self.expire_in is not None and not 0 < self.expire_in <= MAX_EXPIRE_SECONDS:
            raise _invalid_expire_time("set")

    @classmethod
    def from_arguments(cls, args: list[bytes]) -> Self:
        key, value, *options = args
        return cls(key, value, cls._parse_ex_option(options))

    @staticmethod
    def _parse_ex_option(options: list[bytes]) -> int | None:
        """The number from the last `EX seconds` in the options, or None.

        Like Redis, the whole option list is checked for syntax first, and only
        then is the number looked at.

        >>> SetRequest._parse_ex_option([])
        >>> SetRequest._parse_ex_option([b"EX", b"10", b"ex", b"20"])
        20
        >>> SetRequest._parse_ex_option([b"EX", b"abc", b"FOO"])
        Traceback (most recent call last):
            ...
        mini_redis.exceptions.CommandError: syntax error
        """
        seconds_text = None
        remaining = iter(options)
        for option in remaining:
            if option.upper() != b"EX":
                raise CommandError(_SYNTAX_ERROR)
            seconds_text = next(remaining, None)  # the number that follows EX
            if seconds_text is None:
                raise CommandError(_SYNTAX_ERROR)
        return None if seconds_text is None else Int64.parse(seconds_text)
