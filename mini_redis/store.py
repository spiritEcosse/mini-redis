"""The in-memory data: what SET writes and GET reads.

Handlers receive a Store instead of reaching for a module-level dict, so each test
(and, later, each server) gets its own data and its own clock.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

Clock = Callable[[], float]  # seconds; only differences matter, so monotonic is right


class Ttl(Enum):
    """What a key's time to live can be when it is not a number of seconds."""

    MISSING = "no such key"
    PERSISTENT = "the key never expires"


@dataclass(frozen=True)
class _Entry:
    """What one key holds: its value and the moment it stops existing."""

    value: bytes
    expires_at: float | None = None  # None means the key never expires


class Store:
    """Maps keys to values. Keys and values are raw bytes.

    A key can expire. Expiry is lazy: an expired key stays in memory until
    someone reads it. Commands run one at a time (handlers contain no `await`),
    so the store needs no locking.

    Invariant: a key has one entry, holding its value and its expiry together,
    so the two can never disagree. Entries are replaced, never changed.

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
        self._entries: dict[bytes, _Entry] = {}

    def get(self, key: bytes) -> bytes | None:
        """The value of the key, or None when there is no such key or it expired."""
        entry = self._live_entry(key)
        return None if entry is None else entry.value

    def set(self, key: bytes, value: bytes, expire_in: float | None = None) -> None:
        """Store the value, replacing what the key held, including its expiry.

        Without `expire_in` (seconds) the key lives until it is removed.
        """
        expires_at = None if expire_in is None else self._clock() + expire_in
        self._entries[key] = _Entry(value, expires_at)

    def update(self, key: bytes, value: bytes) -> None:
        """Replace the value but keep the key's expiry (unlike `set`, which clears it).

        A missing key, or one that already expired, is created fresh with no expiry.

        >>> store = Store()
        >>> store.update(b"n", b"1")
        >>> store.get(b"n")
        b'1'
        """
        entry = self._live_entry(key)
        expires_at = None if entry is None else entry.expires_at
        self._entries[key] = _Entry(value, expires_at)

    def expire(self, key: bytes, expire_in: float) -> bool:
        """Give an existing key a deadline `expire_in` seconds from now.

        Replaces any earlier deadline. Like Redis, a deadline that is not in the
        future removes the key. True if the key existed.

        >>> store = Store()
        >>> store.set(b"k", b"v")
        >>> store.expire(b"k", 10), store.expire(b"nope", 10)
        (True, False)
        """
        if expire_in <= 0:
            return self.delete(key)
        entry = self._live_entry(key)
        if entry is None:
            return False
        self._entries[key] = _Entry(entry.value, self._clock() + expire_in)
        return True

    def time_to_live(self, key: bytes) -> float | Ttl:
        """Seconds until the key expires, or why there is no such number.

        >>> store = Store(clock=lambda: 100.0)
        >>> store.time_to_live(b"k")
        <Ttl.MISSING: 'no such key'>
        >>> store.set(b"k", b"v")
        >>> store.time_to_live(b"k")
        <Ttl.PERSISTENT: 'the key never expires'>
        >>> store.expire(b"k", 30)
        True
        >>> store.time_to_live(b"k")
        30.0
        """
        entry = self._live_entry(key)
        if entry is None:
            return Ttl.MISSING
        if entry.expires_at is None:
            return Ttl.PERSISTENT
        return entry.expires_at - self._clock()

    def delete(self, key: bytes) -> bool:
        """Remove the key and its expiry. True if there was a live key to remove.

        >>> store = Store()
        >>> store.set(b"k", b"v")
        >>> store.delete(b"k"), store.delete(b"k")
        (True, False)
        """
        if self._live_entry(key) is None:  # a missing key, or one that just expired
            return False
        del self._entries[key]
        return True

    def _live_entry(self, key: bytes) -> _Entry | None:
        """The key's entry, or None. An expired entry is dropped on the way."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        # Strictly past the deadline, like Redis: at the exact moment it is still there.
        if entry.expires_at is not None and self._clock() > entry.expires_at:
            del self._entries[key]
            return None
        return entry
