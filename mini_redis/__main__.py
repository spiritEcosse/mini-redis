import asyncio
import contextlib
import logging
import os

from mini_redis.server import serve_forever
from mini_redis.store import Store

# Connections are logged at INFO. Set MINI_REDIS_LOG=DEBUG to see every command too:
# that costs a lot of speed, so it is off by default.
logging.basicConfig(level=os.environ.get("MINI_REDIS_LOG", "INFO"), format="%(asctime)s %(message)s")
with contextlib.suppress(KeyboardInterrupt):
    asyncio.run(serve_forever(Store()))  # the one store every client shares
