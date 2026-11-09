import asyncio
import contextlib
from collections.abc import Callable

import pytest

from mini_redis.sweeper import sweep_expired, sweep_once

TIMEOUT_SECONDS = 2
POLL_SECONDS = 0.005


async def wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(TIMEOUT_SECONDS):
        while not condition():
            await asyncio.sleep(POLL_SECONDS)


@pytest.fixture
async def running_sweeper(store):
    """Start the sweeper on a short interval and stop it when the test ends."""
    task = asyncio.create_task(sweep_expired(store, interval=POLL_SECONDS))
    yield task
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_sweep_once_removes_expired_keys_nobody_read(store, clock):
    store.set(b"gone", b"1", expire_in=1)
    store.set(b"kept", b"2")
    clock.advance(2)

    await sweep_once(store)

    assert len(store) == 1
    assert store.get(b"kept") == b"2"


async def test_sweep_once_works_through_a_backlog_in_chunks_and_lets_other_tasks_run(store, clock):
    for number in range(100):
        store.set(b"k%d" % number, b"v", expire_in=1)
    clock.advance(2)
    turns = 0

    async def count_event_loop_turns():
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    counter = asyncio.create_task(count_event_loop_turns())
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):  # yielding must not mean waiting
            await sweep_once(store, chunk=10)
    finally:
        counter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await counter

    assert len(store) == 0  # the whole backlog went
    assert turns >= 10  # ...and between chunks the sweeper gave the loop back


async def test_sweep_once_with_nothing_due_removes_nothing(store, clock):
    store.set(b"k", b"v", expire_in=100)

    await sweep_once(store)

    assert len(store) == 1


async def test_the_sweeper_removes_keys_as_they_expire_over_time(store, clock, running_sweeper):
    store.set(b"first", b"1", expire_in=1)
    store.set(b"stays", b"2")

    clock.advance(2)
    await wait_until(lambda: len(store) == 1)

    store.set(b"second", b"3", expire_in=1)  # a key that arrives after the first sweep
    clock.advance(2)
    await wait_until(lambda: len(store) == 1)

    assert store.get(b"stays") == b"2"


async def test_the_sweeper_does_not_touch_keys_that_are_still_alive(store, clock, running_sweeper):
    store.set(b"k", b"v", expire_in=100)

    await asyncio.sleep(POLL_SECONDS * 5)  # several sweeps go by

    assert len(store) == 1


async def test_the_sweeper_stops_when_it_is_cancelled(store):
    task = asyncio.create_task(sweep_expired(store, interval=POLL_SECONDS))
    await asyncio.sleep(POLL_SECONDS * 2)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


async def test_sweep_once_rejects_a_chunk_that_could_never_make_progress(store):
    with pytest.raises(ValueError, match="chunk"):
        await sweep_once(store, chunk=0)


@pytest.mark.parametrize("interval", [0, -1])
async def test_the_sweeper_rejects_an_interval_that_would_spin(store, interval):
    with pytest.raises(ValueError, match="interval"):
        await sweep_expired(store, interval=interval)


async def test_sweep_once_accepts_the_smallest_chunk_and_still_clears_a_backlog(store, clock):
    for number in range(3):
        store.set(b"k%d" % number, b"v", expire_in=1)
    clock.advance(2)

    await sweep_once(store, chunk=1)

    assert len(store) == 0
