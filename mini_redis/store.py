"""The in-memory data: what SET writes and GET reads.

Handlers receive a Store instead of reaching for a module-level dict, so each test
(and, later, each server) gets its own data.
"""


class Store:
    """Maps keys to values. Keys and values are raw bytes.

    Commands run one at a time (handlers contain no `await`), so the store needs
    no locking.

    >>> store = Store()
    >>> store.get(b"k") is None
    True
    >>> store.set(b"k", b"v")
    >>> store.get(b"k")
    b'v'
    """

    def __init__(self) -> None:
        self._data: dict[bytes, bytes] = {}

    def get(self, key: bytes) -> bytes | None:
        """The value of the key, or None when there is no such key."""
        return self._data.get(key)

    def set(self, key: bytes, value: bytes) -> None:
        """Store the value, replacing what the key held before."""
        self._data[key] = value
