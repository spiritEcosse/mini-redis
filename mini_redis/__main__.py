import asyncio
import contextlib
import logging

from mini_redis.server import serve_forever

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
with contextlib.suppress(KeyboardInterrupt):
    asyncio.run(serve_forever())
