"""The in-memory data: what SET writes and GET reads.

Handlers receive a Store instead of reaching for a module-level dict, so each test
(and, later, each server) gets its own data and its own clock.
"""

import time
from collections.abc import Callable

Clock = Callable[[], float]  # seconds; only differences matter, so monotonic is right


class Store:
    """Maps keys to values. Keys and values are raw bytes.

    A key can expire. Expiry is lazy: an expired key stays in memory until
    someone reads it. Commands run one at a time (handlers contain no `await`),
    so the store needs no locking.

    >>> now = [100.0]
    >>> store = Store(clock=lambda: now[0])
    >>> store.get(b"k") is None
    True
    >>> store.set(b"k", b"v", expire_in=10)
    >>> store.get(b"k")
    b'v'
    >>> now[0] += 11
    >>> store.get(b"k") is None
    True
    """

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._data: dict[bytes, bytes] = {}
        self._expires_at: dict[bytes, float] = {}

    def get(self, key: bytes) -> bytes | None:
        """The value of the key, or None when there is no such key or it expired."""
        if self._has_expired(key):  # an expired key is in both dicts
            del self._data[key]
            del self._expires_at[key]
        return self._data.get(key)

    def set(self, key: bytes, value: bytes, expire_in: float | None = None) -> None:
        """Store the value, replacing what the key held, including its expiry.

        Without `expire_in` (seconds) the key lives until it is removed.
        """
        self._data[key] = value
        if expire_in is None:
            self._expires_at.pop(key, None)
        else:
            self._expires_at[key] = self._clock() + expire_in

    def update(self, key: bytes, value: bytes) -> None:
        """Replace the value but keep the key's expiry (unlike `set`, which clears it).

        A missing key, or one that already expired, is created fresh with no expiry.

        >>> store = Store()
        >>> store.update(b"n", b"1")
        >>> store.get(b"n")
        b'1'
        """
        self.get(key)  # first drops an expired key, so it cannot pass its old deadline on
        self._data[key] = value

    def delete(self, key: bytes) -> bool:
        """Remove the key and its expiry. True if there was a live key to remove.

        >>> store = Store()
        >>> store.set(b"k", b"v")
        >>> store.delete(b"k"), store.delete(b"k")
        (True, False)
        """
        if self.get(key) is None:  # a missing key, or one that just expired
            return False
        del self._data[key]
        self._expires_at.pop(key, None)  # the key may have no expiry
        return True

    def _has_expired(self, key: bytes) -> bool:
        # Strictly past the deadline, like Redis: at the exact moment it is still there.
        deadline = self._expires_at.get(key)
        return deadline is not None and self._clock() > deadline
