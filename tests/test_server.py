import asyncio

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


async def test_empty_command_is_skipped_without_a_reply(server_port):
    await exchange(server_port, b"*0\r\n" + PING, b"+PONG\r\n")


async def test_clients_are_served_independently(server_port):
    await asyncio.gather(
        exchange(server_port, PING, b"+PONG\r\n"),
        exchange(server_port, PING, b"+PONG\r\n"),
    )


async def test_malformed_input_closes_the_connection(server_port):
    reader, writer = await asyncio.open_connection(HOST, server_port)
    try:
        writer.write(b"hello\r\n")
        await writer.drain()
        async with asyncio.timeout(TIMEOUT_SECONDS):
            assert await reader.read() == b""  # EOF: the server hung up
    finally:
        writer.close()
        await writer.wait_closed()
