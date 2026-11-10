"""TCP server: accepts connections, runs the commands clients send, and replies."""

import asyncio
import contextlib
import functools
import logging
import reprlib
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Final

from mini_redis.commands import execute
from mini_redis.exceptions import ProtocolError
from mini_redis.parser import read_command
from mini_redis.resp import error_reply
from mini_redis.store import Store
from mini_redis.sweeper import SWEEP_INTERVAL_SECONDS, sweep_expired

HOST: Final = "127.0.0.1"
PORT: Final = 6380

logger = logging.getLogger("mini_redis")

ClientHandler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]

@contextlib.asynccontextmanager
async def closing(writer: asyncio.StreamWriter) -> AsyncIterator[asyncio.StreamWriter]:
    try:
        yield writer
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()

def log_connection(handler: ClientHandler) -> ClientHandler:
    @functools.wraps(handler)
    async def wrapper(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        logger.info("client connected: %s", peer)
        try:
            await handler(reader, writer)
        except ConnectionError as error:
            logger.warning("connection error %s: %s", peer, error)
        except ProtocolError as exc:
            logger.warning("protocol error from %s: %s", peer, exc)
        finally:
            logger.info("client disconnected: %s", peer)
    return wrapper

def client_handler(store: Store) -> ClientHandler:
    """Build the connection handler that runs every client's commands on this store."""

    @log_connection
    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        async with closing(writer):
            try:
                while (command := await read_command(reader)) is not None:
                    if logger.isEnabledFor(logging.DEBUG):  # building the text costs, even if dropped
                        logger.debug("command from %s: %s", peer, reprlib.repr(command))
                    if command:  # `*0` is an empty command, which Redis silently ignores
                        writer.write(execute(store, command))
                        await writer.drain()
            except ProtocolError as error:
                # Like Redis: say what was wrong, then hang up (after this the
                # stream cannot be trusted to line up with commands again).
                writer.write(error_reply(f"Protocol error: {error}"))
                await writer.drain()
                raise  # log_connection logs it

    return handle_client

async def serve_forever(
    store: Store,
    host: str = HOST,
    port: int = PORT,
    sweep_interval: float = SWEEP_INTERVAL_SECONDS,
) -> None:
    server = await asyncio.start_server(client_handler(store), host, port)
    addresses = ", ".join(str(sock.getsockname()) for sock in server.sockets)
    logger.info("listening on %s", addresses)
    # A TaskGroup, so a bug in the sweeper stops the server loudly instead of
    # leaving it running with expired keys piling up, and so that stopping the
    # server stops the sweeper too.
    async with server, asyncio.TaskGroup() as background:
        background.create_task(sweep_expired(store, sweep_interval))
        await server.serve_forever()
