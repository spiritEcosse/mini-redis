import asyncio
from collections.abc import AsyncIterator

import pytest

from mini_redis.server import handle_client


@pytest.fixture
async def server_port() -> AsyncIterator[int]:
    """Run the server on a free port for the duration of one test."""
    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        server.close_clients()  # a test that fails midway must not hang on teardown
        await server.wait_closed()
