"""The in-memory data: what SET writes and GET reads.

Handlers receive a Store instead of reaching for a module-level dict, so each test
(and, later, each server) gets its own data and its own clock.
"""

import heapq
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Final

from mini_redis.exceptions import WrongTypeError

type Value = bytes | tuple[bytes, ...]  # a string, or a list with its first element first

Clock = Callable[[], float]  # seconds; only differences matter, so monotonic is right


class Ttl(Enum):
    """What a key's time to live can be when it is not a number of seconds."""

    MISSING = "no such key"
    PERSISTENT = "the key never expires"


@dataclass(frozen=True)
class _Entry:
    """What one key holds: its value and the moment it stops existing."""

    value: Value
    expires_at: float | None = None  # None means the key never expires


class Store:
    """Maps keys to values. Keys are raw bytes; a value is a string (bytes) or a list.

    Asking for the wrong kind of value raises WrongTypeError. A list is a tuple,
    so like everything else here it is replaced, never changed.

    A key can expire. Expiry is lazy and active: reading an expired key hides it
    and drops it, and `remove_expired` (run regularly by the sweeper) drops the
    ones nobody reads. Commands run one at a time (handlers contain no `await`),
    so the store needs no locking.

    Invariant: a key has one entry, holding its value and its expiry together,
    so the two can never disagree. Entries are replaced, never changed.

    To find expired keys without scanning every key, the store also keeps a heap
    of (deadline, key) pairs. Every entry that has an expiry has its pair in the
    heap. Pairs of keys that were since overwritten, deleted or given a new
    deadline stay behind and are recognised as stale by comparing the deadline
    with the entry's current one.

    >>> clock = [100.0]  # a clock we can move by hand
    >>> store = Store(clock=lambda: clock[0])
    >>> store.set(b"k", b"v", expire_in=10)
    >>> store.get(b"k")
    b'v'
    >>> clock[0] += 11  # now past the deadline
    >>> store.get(b"k") is None
    True
    """

    # The heap may hold this many pairs more than twice the keys before it is rebuilt.
    _SCHEDULE_SLACK: Final = 1000

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[bytes, _Entry] = {}
        self._deadlines: list[tuple[float, bytes]] = []

    def __len__(self) -> int:
        """How many keys are held. Expired keys not yet removed still count."""
        return len(self._entries)

    def get(self, key: bytes) -> bytes | None:
        """The value of the key, or None when there is no such key or it expired."""
        entry = self._live_entry(key)
        if entry is None:
            return None
        if not isinstance(entry.value, bytes):
            raise WrongTypeError
        return entry.value

    def get_list(self, key: bytes) -> tuple[bytes, ...]:
        """The list the key holds, first element first. Empty when there is no such key.

        >>> store = Store()
        >>> store.push_left(b"k", (b"a", b"b"))
        2
        >>> store.get_list(b"k")
        (b'b', b'a')
        """
        entry = self._live_entry(key)
        if entry is None:
            return ()
        if isinstance(entry.value, bytes):
            raise WrongTypeError
        return entry.value

    def list_range(self, key: bytes, start: int, stop: int) -> tuple[bytes, ...]:
        """The elements from position `start` to `stop`, both included.

        Positions count from 0; a negative one counts from the end (-1 is the
        last). Positions outside the list are cut to it, and a range that holds
        nothing is empty. Like Redis, and unlike Python slices.

        >>> store = Store()
        >>> store.push_left(b"k", (b"c", b"b", b"a"))
        3
        >>> store.list_range(b"k", 0, -1), store.list_range(b"k", -2, 100), store.list_range(b"k", 2, 1)
        ((b'a', b'b', b'c'), (b'b', b'c'), ())
        """
        items = self.get_list(key)
        size = len(items)
        first = max(start + size if start < 0 else start, 0)
        last = stop + size if stop < 0 else stop
        if first > last:  # also keeps a negative `last` from slicing from the end
            return ()
        return items[first : last + 1]  # a slice already stops at the end of the list

    def push_left(self, key: bytes, values: tuple[bytes, ...]) -> int:
        """Put the values in front of the list, one by one, so the last ends up first.

        Makes the list when there is none and keeps the expiry of an existing
        one. Returns the new length of the list.

        >>> store = Store()
        >>> store.push_left(b"k", (b"a",)), store.push_left(b"k", (b"b", b"c"))
        (1, 3)
        """
        entry = self._live_entry(key)
        if entry is None:
            current: tuple[bytes, ...] = ()
            expires_at = None
        elif isinstance(entry.value, bytes):
            raise WrongTypeError
        else:
            current, expires_at = entry.value, entry.expires_at
        pushed = (*reversed(values), *current)  # one copy per command, not per value
        # Written directly, not through _put: the deadline is unchanged.
        self._entries[key] = _Entry(pushed, expires_at)
        return len(pushed)

    def set(self, key: bytes, value: bytes, expire_in: float | None = None) -> None:
        """Store the value, replacing what the key held, including its expiry.

        Without `expire_in` (seconds) the key lives until it is removed.
        """
        expires_at = None if expire_in is None else self._clock() + expire_in
        self._put(key, value, expires_at)

    def update(self, key: bytes, value: bytes) -> None:
        """Replace the value but keep the key's expiry (unlike `set`, which clears it).

        A missing key, or one that already expired, is created fresh with no expiry.

        >>> store = Store()
        >>> store.update(b"n", b"1")
        >>> store.get(b"n")
        b'1'
        """
        entry = self._live_entry(key)
        if entry is not None and not isinstance(entry.value, bytes):
            raise WrongTypeError
        expires_at = None if entry is None else entry.expires_at
        # Written directly, not through _put: the deadline is unchanged, so the
        # key's pair in the schedule is still the right one.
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
        self._put(key, entry.value, self._clock() + expire_in)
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

    def remove_expired(self, max_steps: int) -> int:
        """Remove keys whose deadline has passed, without waiting for a read.

        Looks at no more than `max_steps` due deadlines, so one call cannot hold
        up the server however many keys expired. Returns how many it looked at:
        a number below `max_steps` means nothing more was due.

        >>> now = [0.0]
        >>> store = Store(clock=lambda: now[0])
        >>> store.set(b"k", b"v", expire_in=1)
        >>> now[0] = 2.0
        >>> len(store), store.remove_expired(max_steps=10), len(store)
        (1, 1, 0)
        """
        now = self._clock()
        steps = 0
        while steps < max_steps and self._deadlines and self._deadlines[0][0] < now:
            deadline, key = heapq.heappop(self._deadlines)
            steps += 1
            entry = self._entries.get(key)
            if entry is not None and entry.expires_at == deadline:  # else the pair is stale
                del self._entries[key]
        return steps

    def _put(self, key: bytes, value: Value, expires_at: float | None) -> None:
        """Write the entry, then schedule its deadline. The order matters:
        _schedule may rebuild the schedule from the entries, which must already
        include this one."""
        self._entries[key] = _Entry(value, expires_at)
        if expires_at is not None:
            self._schedule(key, expires_at)

    def _schedule(self, key: bytes, expires_at: float) -> None:
        heapq.heappush(self._deadlines, (expires_at, key))
        if len(self._deadlines) > 2 * len(self._entries) + self._SCHEDULE_SLACK:
            # mostly stale pairs (keys reset again and again): keep only the live ones
            self._deadlines = [
                (entry.expires_at, entry_key)
                for entry_key, entry in self._entries.items()
                if entry.expires_at is not None
            ]
            heapq.heapify(self._deadlines)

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
