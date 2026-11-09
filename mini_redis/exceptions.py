class ProtocolError(Exception):
    """The client sent bytes that are not a valid RESP command."""


class CommandError(Exception):
    """A command was well-formed RESP but its arguments are wrong.

    The message becomes the `-ERR ...` reply. It is the client's mistake, not a
    bug in the server, so nothing is logged.
    """
