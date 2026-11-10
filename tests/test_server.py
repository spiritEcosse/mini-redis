import asyncio
import contextlib
import logging

import pytest

from mini_redis import commands, server
from mini_redis.commands import CommandSpec
from mini_redis.server import log_connection, serve_forever

HOST = "127.0.0.1"
TIMEOUT_SECONDS = 2
PING = b"*1\r\n$4\r\nPING\r\n"


async def exchange(port: int, request: bytes, expected: bytes) -> None:
    """Send the request, then require exactly the expected reply bytes."""
    reader, writer = await asyncio.open_connection(HOST, port)
    try:
        writer.write(request)
        await writer.drain()
        async with asyncio.timeout(TIMEOUT_SECONDS):
            reply = await reader.readexactly(len(expected))
        assert reply == expected
    finally:
        writer.close()
        await writer.wait_closed()


async def test_ping_gets_pong(server_port):
    await exchange(server_port, PING, b"+PONG\r\n")


async def test_ping_with_a_message_echoes_it(server_port):
    request = b"*2\r\n$4\r\nPING\r\n$5\r\nhello\r\n"

    await exchange(server_port, request, b"$5\r\nhello\r\n")


async def test_pipelined_commands_are_answered_in_order(server_port):
    ping_x = b"*2\r\n$4\r\nPING\r\n$1\r\nx\r\n"

    await exchange(server_port, PING + ping_x + PING, b"+PONG\r\n$1\r\nx\r\n+PONG\r\n")


async def test_unknown_command_gets_an_error_and_the_connection_stays_usable(server_port):
    foo = b"*1\r\n$3\r\nFOO\r\n"

    await exchange(server_port, foo + PING, b"-ERR unknown command 'FOO'\r\n+PONG\r\n")


async def test_redis_cli_startup_commands_are_answered_and_the_connection_stays_usable(server_port):
    command_docs = b"*2\r\n$7\r\nCOMMAND\r\n$4\r\nDOCS\r\n"
    bare_command = b"*1\r\n$7\r\nCOMMAND\r\n"

    await exchange(server_port, command_docs + bare_command + PING, b"*0\r\n*0\r\n+PONG\r\n")


async def test_a_failing_command_gets_an_error_and_the_connection_stays_usable(
    server_port, monkeypatch
):
    def boom(store, args):
        raise RuntimeError("bug in the handler")

    monkeypatch.setitem(commands.COMMANDS, b"BOOM", CommandSpec(boom))
    boom_request = b"*1\r\n$4\r\nBOOM\r\n"

    await exchange(server_port, boom_request + PING, b"-ERR internal error\r\n+PONG\r\n")


async def test_set_then_get_over_the_wire(server_port):
    set_k_v = b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n"
    get_k = b"*2\r\n$3\r\nGET\r\n$1\r\nk\r\n"
    get_missing = b"*2\r\n$3\r\nGET\r\n$4\r\nnope\r\n"

    await exchange(server_port, set_k_v + get_k + get_missing, b"+OK\r\n$1\r\nv\r\n$-1\r\n")


async def test_a_value_set_by_one_client_is_seen_by_another(server_port):
    set_k_v = b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n"
    get_k = b"*2\r\n$3\r\nGET\r\n$1\r\nk\r\n"

    await exchange(server_port, set_k_v, b"+OK\r\n")
    await exchange(server_port, get_k, b"$1\r\nv\r\n")


async def test_a_key_set_with_ex_disappears_when_its_time_is_up(server_port, clock):
    set_with_ex = b"*5\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n$2\r\nEX\r\n$2\r\n10\r\n"
    get_k = b"*2\r\n$3\r\nGET\r\n$1\r\nk\r\n"

    await exchange(server_port, set_with_ex + get_k, b"+OK\r\n$1\r\nv\r\n")
    clock.advance(11)
    await exchange(server_port, get_k, b"$-1\r\n")


async def test_del_over_the_wire(server_port):
    set_a = b"*3\r\n$3\r\nSET\r\n$1\r\na\r\n$1\r\n1\r\n"
    del_a_b = b"*3\r\n$3\r\nDEL\r\n$1\r\na\r\n$1\r\nb\r\n"
    get_a = b"*2\r\n$3\r\nGET\r\n$1\r\na\r\n"

    await exchange(server_port, set_a + del_a_b + get_a, b"+OK\r\n:1\r\n$-1\r\n")


async def test_incr_over_the_wire(server_port):
    incr_n = b"*2\r\n$4\r\nINCR\r\n$1\r\nn\r\n"
    get_n = b"*2\r\n$3\r\nGET\r\n$1\r\nn\r\n"

    await exchange(server_port, incr_n + incr_n + get_n, b":1\r\n:2\r\n$1\r\n2\r\n")


async def test_expire_and_ttl_over_the_wire(server_port, clock):
    set_k = b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n"
    expire_k = b"*3\r\n$6\r\nEXPIRE\r\n$1\r\nk\r\n$2\r\n10\r\n"
    ttl_k = b"*2\r\n$3\r\nTTL\r\n$1\r\nk\r\n"

    await exchange(server_port, set_k + ttl_k + expire_k + ttl_k, b"+OK\r\n:-1\r\n:1\r\n:10\r\n")
    clock.advance(11)
    await exchange(server_port, ttl_k, b":-2\r\n")


async def test_empty_command_is_skipped_without_a_reply(server_port):
    await exchange(server_port, b"*0\r\n" + PING, b"+PONG\r\n")


async def test_clients_are_served_independently(server_port):
    await asyncio.gather(
        exchange(server_port, PING, b"+PONG\r\n"),
        exchange(server_port, PING, b"+PONG\r\n"),
    )


class FakeWriter:
    """Just enough of a StreamWriter for log_connection, which only asks for the peer."""

    def get_extra_info(self, name):
        return ("127.0.0.1", 54321)


async def test_a_connection_error_in_the_handler_is_logged_and_not_raised(caplog):
    caplog.set_level(logging.INFO, logger="mini_redis")

    async def resetting_handler(reader, writer):
        raise ConnectionResetError("peer reset")

    await log_connection(resetting_handler)(None, FakeWriter())

    messages = [record.getMessage() for record in caplog.records]
    assert any("connection error" in m and "peer reset" in m for m in messages)
    assert messages[-1].startswith("client disconnected")  # the finally block still ran


async def test_serve_forever_runs_the_sweeper_so_unread_expired_keys_go(store, clock, unused_port):
    store.set(b"gone", b"v", expire_in=1)
    clock.advance(2)
    server = asyncio.create_task(serve_forever(store, HOST, unused_port, sweep_interval=0.005))
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            while len(store) > 0:
                await asyncio.sleep(0.005)
    finally:
        server.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await server


async def read_until_closed(port: int, request: bytes) -> bytes:
    """Send the request and return everything the server says before it hangs up."""
    reader, writer = await asyncio.open_connection(HOST, port)
    try:
        writer.write(request)
        await writer.drain()
        async with asyncio.timeout(TIMEOUT_SECONDS):  # a server that never hangs up fails here
            return await reader.read()
    finally:
        writer.close()
        await writer.wait_closed()


async def test_malformed_input_gets_a_protocol_error_reply_and_the_connection_is_closed(server_port):
    reply = await read_until_closed(server_port, b"*x\r\n")

    assert reply == b"-ERR Protocol error: invalid multibulk length\r\n"


async def test_commands_before_the_malformed_input_are_still_answered(server_port):
    reply = await read_until_closed(server_port, PING + b"*1\r\n:4\r\n")

    assert reply == b"+PONG\r\n-ERR Protocol error: expected '$', got ':'\r\n"


async def test_a_protocol_error_is_still_logged_as_a_warning(server_port, caplog):
    caplog.set_level(logging.WARNING, logger="mini_redis")

    await read_until_closed(server_port, b"*x\r\n")

    assert any("protocol error" in record.getMessage() for record in caplog.records)


async def test_inline_commands_are_answered_like_resp_ones(server_port):
    request = b'PING\r\nSET k "hello world"\r\nGET k\r\n'

    await exchange(server_port, request, b"+PONG\r\n+OK\r\n$11\r\nhello world\r\n")


async def test_blank_inline_lines_get_no_reply(server_port):
    await exchange(server_port, b"\r\n  \r\n" + PING, b"+PONG\r\n")


async def test_unbalanced_quotes_get_a_protocol_error_and_the_connection_is_closed(server_port):
    reply = await read_until_closed(server_port, b'SET k "oops\r\n')

    assert reply == b"-ERR Protocol error: unbalanced quotes in request\r\n"


async def test_commands_are_not_logged_at_info_level(server_port, caplog):
    caplog.set_level(logging.INFO, logger="mini_redis")

    await exchange(server_port, PING, b"+PONG\r\n")

    assert not any("command from" in record.getMessage() for record in caplog.records)


async def test_the_text_of_a_command_is_not_even_built_unless_debug_is_on(server_port, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="mini_redis")
    calls = []
    monkeypatch.setattr(server.reprlib, "repr", lambda value: calls.append(value) or "")

    await exchange(server_port, PING, b"+PONG\r\n")

    assert calls == []  # formatting it for a log line nobody reads is real work on every command


async def test_commands_are_logged_at_debug_level(server_port, caplog):
    caplog.set_level(logging.DEBUG, logger="mini_redis")

    await exchange(server_port, b"*2\r\n$4\r\nPING\r\n$2\r\nhi\r\n", b"$2\r\nhi\r\n")

    assert any("command from" in record.getMessage() and "b'hi'" in record.getMessage() for record in caplog.records)


@pytest.fixture
def drain_calls(monkeypatch):
    """Count the drain() calls, which wait for the client to keep up."""
    calls = []
    original = asyncio.StreamWriter.drain

    async def counting_drain(self):
        calls.append(1)
        await original(self)

    monkeypatch.setattr(asyncio.StreamWriter, "drain", counting_drain)
    return calls


async def test_many_pipelined_commands_are_answered_in_order_with_few_drains(server_port, drain_calls):
    count = 50

    await exchange(server_port, PING * count, b"+PONG\r\n" * count)

    assert len(drain_calls) < count  # one per batch of replies, not one per reply


async def test_replies_are_flushed_in_bounded_batches(server_port, drain_calls, monkeypatch):
    monkeypatch.setattr(server, "FLUSH_BYTES", 10)  # a ping reply is 7 bytes: flush every 2

    await exchange(server_port, PING * 5, b"+PONG\r\n" * 5)

    assert len(drain_calls) >= 2  # not all five replies waited for the end of the batch
