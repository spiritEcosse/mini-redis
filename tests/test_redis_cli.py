"""Drive the real redis-cli binary against the server (skipped if it is not installed)."""

import asyncio
import shutil

import pytest

pytestmark = pytest.mark.skipif(
    shutil.which("redis-cli") is None, reason="redis-cli is not installed"
)

TIMEOUT_SECONDS = 5


async def redis_cli(port: int, *arguments: str, stdin: bytes | None = None) -> str:
    """Run redis-cli once and return what it printed (stdout and stderr together)."""
    process = await asyncio.create_subprocess_exec(
        "redis-cli",
        "-p",
        str(port),
        *arguments,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            output, _ = await process.communicate(stdin)
    finally:
        if process.returncode is None:  # timed out: don't leave a hung client behind
            process.kill()
            await process.wait()
    return output.decode()


async def test_ping(server_port):
    assert await redis_cli(server_port, "ping") == "PONG\n"


async def test_ping_with_a_message(server_port):
    assert await redis_cli(server_port, "ping", "hello") == "hello\n"


# Note: when its output is not a terminal, redis-cli prints a blank line after an
# error reply. Real Redis gives the same bytes, so the expectations below include it.


async def test_unknown_command_prints_the_servers_error(server_port):
    output = await redis_cli(server_port, "foo", "a")

    assert output == "ERR unknown command 'foo', with args beginning with: 'a' \n\n"


async def test_wrong_number_of_arguments_prints_the_servers_error(server_port):
    output = await redis_cli(server_port, "ping", "a", "b")

    assert output == "ERR wrong number of arguments for 'ping' command\n\n"


async def test_several_commands_over_one_connection(server_port):
    output = await redis_cli(server_port, stdin=b"ping\nping hi\nfoo\n")

    assert output == "PONG\nhi\nERR unknown command 'foo'\n\n"


async def test_set_then_get_over_one_connection(server_port):
    output = await redis_cli(server_port, stdin=b"set k hello\nget k\nget missing\n")

    assert output == "OK\nhello\n\n"  # a missing key prints an empty line, not an error


async def test_set_with_the_wrong_number_of_arguments_prints_the_servers_error(server_port):
    output = await redis_cli(server_port, "set", "k")

    assert output == "ERR wrong number of arguments for 'set' command\n\n"


async def test_set_with_ex_over_the_real_client(server_port, clock):
    output = await redis_cli(server_port, stdin=b"set k v ex 10\nget k\n")
    assert output == "OK\nv\n"

    clock.advance(11)
    assert await redis_cli(server_port, "get", "k") == "\n"


async def test_set_with_a_bad_expiry_prints_the_servers_error(server_port):
    output = await redis_cli(server_port, "set", "k", "v", "ex", "0")

    assert output == "ERR invalid expire time in 'set' command\n\n"


async def test_del_over_one_connection(server_port):
    output = await redis_cli(server_port, stdin=b"set a 1\nset b 2\ndel a a b nope\nget a\ndel\n")

    # the last reply is an error, which redis-cli follows with a blank line
    assert output == "OK\nOK\n2\n\nERR wrong number of arguments for 'del' command\n\n"


async def test_incr_over_one_connection(server_port):
    output = await redis_cli(server_port, stdin=b"incr n\nincr n\nset s abc\nincr s\nget n\n")

    assert output == "1\n2\nOK\nERR value is not an integer or out of range\n\n2\n"


async def test_expire_and_ttl_over_one_connection(server_port, clock):
    output = await redis_cli(server_port, stdin=b"set k v\nttl k\nexpire k 100\nttl k\nttl nope\n")

    assert output == "OK\n-1\n1\n100\n-2\n"


async def test_expire_with_a_bad_value_prints_the_servers_error(server_port):
    output = await redis_cli(server_port, "expire", "k", "abc")

    assert output == "ERR value is not an integer or out of range\n\n"
