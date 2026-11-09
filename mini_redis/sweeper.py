"""Active expiry: removes expired keys that nobody reads.

Reads already hide an expired key and drop it (lazy expiry), but a key that is
never read again would stay in memory forever. This task sweeps those out.

Each call to Store.remove_expired is a synchronous chunk of bounded work, so a
sweep never holds up the server for long. Between chunks the sweeper hands
control back to the event loop, so client commands run in the gaps.
"""

import asyncio
from typing import Final

from mini_redis.store import Store

SWEEP_INTERVAL_SECONDS: Final = 0.1  # the same rate as Redis's default of 10 sweeps a second
SWEEP_CHUNK: Final = 1000  # deadlines looked at before the event loop gets a turn


async def sweep_once(store: Store, chunk: int = SWEEP_CHUNK) -> None:
    """Remove everything that is due now, a chunk at a time.

    >>> async def demo():
    ...     now = [0.0]
    ...     store = Store(clock=lambda: now[0])
    ...     store.set(b"k", b"v", expire_in=1)
    ...     now[0] = 2.0
    ...     await sweep_once(store)
    ...     return len(store)
    >>> asyncio.run(demo())
    0
    """
    if chunk < 1:
        raise ValueError(f"chunk must be at least 1, got {chunk}")
    while store.remove_expired(chunk) == chunk:  # a full chunk: there may be more due
        await asyncio.sleep(0)


async def sweep_expired(store: Store, interval: float = SWEEP_INTERVAL_SECONDS) -> None:
    """Sweep every `interval` seconds until cancelled."""
    if interval <= 0:
        raise ValueError(f"interval must be positive, got {interval}")
    while True:
        await asyncio.sleep(interval)
        await sweep_once(store)
