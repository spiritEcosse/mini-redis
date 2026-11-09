import asyncio
import socket
from collections.abc import AsyncIterator

import pytest

from mini_redis.server import client_handler
from mini_redis.store import Store


class FakeClock:
    """A clock that only moves when a test says so, so no test ever sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(clock: FakeClock) -> Store:
    """A fresh, empty store for one test, running on the fake clock."""
    return Store(clock)


@pytest.fixture
async def server_port(store: Store) -> AsyncIterator[int]:
    """Run the server on a free port for the duration of one test."""
    server = await asyncio.start_server(client_handler(store), "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        server.close_clients()  # a test that fails midway must not hang on teardown
        await server.wait_closed()


@pytest.fixture
def unused_port() -> int:
    """A port nothing is listening on right now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
