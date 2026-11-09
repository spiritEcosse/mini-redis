import asyncio
import contextlib
import logging

from mini_redis.server import serve_forever
from mini_redis.store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
with contextlib.suppress(KeyboardInterrupt):
    asyncio.run(serve_forever(Store()))  # the one store every client shares
