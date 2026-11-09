class ProtocolError(Exception):
    """The client sent bytes that are not a valid RESP command."""


class CommandError(Exception):
    """A command was well-formed RESP but its arguments are wrong.

    The message becomes the `-ERR ...` reply (the code can differ, see
    WrongTypeError). It is the client's mistake, not a bug in the server, so
    nothing is logged.
    """

    code = "ERR"


class WrongTypeError(CommandError):
    """The key holds a different kind of value than the command works on.

    >>> str(WrongTypeError())
    'Operation against a key holding the wrong kind of value'
    >>> WrongTypeError.code
    'WRONGTYPE'
    """

    code = "WRONGTYPE"

    def __init__(self) -> None:
        super().__init__("Operation against a key holding the wrong kind of value")
