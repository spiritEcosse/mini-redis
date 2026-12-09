# mini-redis

A Redis-compatible in-memory server in pure `asyncio` Python, with no runtime dependencies.
It speaks RESP2, so `redis-cli`, `redis-benchmark` and client libraries work against it.

It is a learning project, not a Redis replacement. The aim is code that is small, strictly typed
and heavily tested, with every limit and trade-off written down (see below).

## Run

```sh
uv sync
uv run python -m mini_redis --port 6380      # MINI_REDIS_LOG=DEBUG logs every command
redis-cli -p 6380 SET greeting hello EX 60
redis-cli -p 6380 GET greeting
```

Plain-text (inline) commands also work: `printf 'PING\r\n' | nc 127.0.0.1 6380`.

## Commands

| Command | Notes |
|---|---|
| `PING [message]` | |
| `SET key value [EX seconds]` | clears any earlier expiry |
| `GET key` | `WRONGTYPE` error on a list |
| `DEL key [key ...]` | |
| `INCR key` | strict int64, overflow is an error; keeps the key's expiry |
| `LPUSH key value [value ...]` | |
| `LRANGE key start stop` | negative indexes count from the end, like Redis |
| `EXPIRE key seconds` | zero or negative removes the key |
| `TTL key` | `-1` no expiry, `-2` no such key |
| `COMMAND ...` | stub, so `redis-cli` starts cleanly |

## Architecture

```
bytes ─► CommandParser ─► execute(store, command) ─► reply bytes ─► socket
         (parser.py,        (commands.py + requests.py)
          inline.py)                  │
                                      ▼
                            Store (store.py) ◄── sweeper (sweeper.py)
```

- **`parser.py`**: an incremental RESP2 parser that does no I/O. `feed(bytes)` yields the complete
  commands, and half a command waits for the next chunk. That makes it testable without sockets
  and lets the server read once and answer every pipelined command in the chunk with one write.
  A regex-based fast path handles whole, well-formed arrays; anything unusual falls back to a
  careful byte-by-byte path, so both paths give identical results (a test compares them).
- **`requests.py`**: each command has a frozen dataclass that validates its arguments once. A
  handler that receives a request can trust it. Number parsing is Redis's strict int64 format,
  not Python's `int()` (no `+1`, no `1_0`, no leading zeros).
- **`commands.py`**: a table maps a command name to its handler and argument count, so a wrong
  count is rejected before any handler runs.
- **`store.py`**: keys map to a single entry holding value and deadline together, so they cannot
  disagree. Expiry is lazy (a read drops an expired key) and active (a sweeper removes the rest),
  using a min-heap of deadlines so the sweeper never scans every key.
- **`server.py`**: one task per connection under a `TaskGroup`, so a crashing sweeper stops the
  server loudly instead of leaving it half-alive.

## Design decisions

- **Handlers contain no `await`.** Each command runs to completion before the next starts, so
  the store needs no locks, the same single-threaded model as Redis.
- **Values are immutable** (`bytes`, or a `tuple` for lists). An entry is replaced, never changed.
  This keeps the invariants simple, and it has a cost (see limitations).
- **Protocol errors answer first, then close.** Like Redis, the server replies to the commands
  before the bad one, sends `-ERR Protocol error: ...`, and hangs up, because the stream can no
  longer be trusted to line up with commands.
- **Error messages copy real Redis's wording**, and client-controlled text echoed in an error is
  length-capped and flattened to one line, so a client cannot inject fake replies through CRLF.
- **Everything is bounded**: array length, bulk length, bytes per command, header line length.
- **Tests are the specification**: unit tests for each module, doctests in the code, socket-level
  server tests, and a `redis-cli` test.

## Known limitations

- **`LPUSH` is O(n)**, not O(1) as in Redis: a list is an immutable tuple, so each push copies it.
  Pushing 100,000 values one by one onto a single list was measured at about 4,000 requests/s,
  against about 200,000 for `GET`/`INCR` (`redis-benchmark -P 16 -n 100000`, one laptop run, so
  treat it as a rough order of magnitude). A `collections.deque` would fix it at the price of
  giving up immutability.
- **Rebuilding the deadline heap is O(n)** and happens inside a command. It is rare (amortised
  cheap), but that one command pauses.
- **No protection against slow or numerous clients**: no read timeout, no connection limit, and
  up to 64 MiB of buffered data per connection.
- **No persistence, replication, pub/sub, transactions or authentication**, and it listens on
  localhost by default.

## Development

```sh
uv run pytest            # tests and doctests
uv run ruff check . && uv run ruff format --check .
uv run mypy              # strict
```

Python 3.13 or newer. CI runs lint, types and tests on 3.13 and 3.14.
