"""Run the server: `python -m mini_redis [--host HOST] [--port PORT]`."""

import argparse
import asyncio
import contextlib
import logging
import os

from mini_redis.server import HOST, PORT, serve_forever
from mini_redis.store import Store


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mini_redis", description="A small Redis-compatible server.")
    parser.add_argument("--host", default=HOST, help="address to listen on (default: %(default)s)")
    parser.add_argument("--port", type=int, default=PORT, help="port to listen on (default: %(default)s)")
    args = parser.parse_args(argv)

    # Connections are logged at INFO. Set MINI_REDIS_LOG=DEBUG to see every command too:
    # that costs a lot of speed, so it is off by default.
    logging.basicConfig(level=os.environ.get("MINI_REDIS_LOG", "INFO"), format="%(asctime)s %(message)s")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve_forever(Store(), args.host, args.port))  # the one store every client shares


if __name__ == "__main__":
    main()
