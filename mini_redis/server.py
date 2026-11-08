"""TCP server: accepts connections and logs what it receives (step 1)."""

import asyncio
import contextlib
import functools
import logging

HOST = "127.0.0.1"
PORT = 6380
READ_CHUNK_SIZE = 4096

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
        finally:
            logger.info("client disconnected: %s", peer)
    return wrapper

@log_connection
async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    peer = writer.get_extra_info("peername")
    async with closing(writer):
        while data := await reader.read(READ_CHUNK_SIZE):
            logger.info("received from %s: %r", peer, data)

async def serve_forever(host: str = HOST, port: int = PORT) -> None:
    server = await asyncio.start_server(handle_client, host, port)
    addresses = ", ".join(str(sock.getsockname()) for sock in server.sockets)
    logger.info("listening on %s", addresses)
    async with server:
        await server.serve_forever()
