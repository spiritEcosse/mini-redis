class ProtocolError(Exception):
    """The client sent bytes that are not a valid RESP command."""
