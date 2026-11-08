"""TCP server: accepts connections and logs what it receives (step 1)."""

import asyncio
import contextlib
import functools
import logging

from mini_redis.exceptions import ProtocolError
from mini_redis.parser import read_command

HOST = "127.0.0.1"
PORT = 6380

logger = logging.getLogger("mini_redis")

@contextlib.asynccontextmanager
async def closing(writer: asyncio.StreamWriter) -> AsyncIterator[asyncio.StreamWriter]:
    try:
        yield writer
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()

def log_connection(handler):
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

@log_connection
async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    peer = writer.get_extra_info("peername")
    async with closing(writer):
        while (command := await read_command(reader)) is not None:
            logger.info("command from %s: %r", peer, command)

async def serve_forever(host: str = HOST, port: int = PORT) -> None:
    server = await asyncio.start_server(handle_client, host, port)
    addresses = ", ".join(str(sock.getsockname()) for sock in server.sockets)
    logger.info("listening on %s", addresses)
    async with server:
        await server.serve_forever()
