import pytest

from mini_redis.commands import execute


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ([b"PING"], b"+PONG\r\n"),
        ([b"ping"], b"+PONG\r\n"),  # command names are case-insensitive
        ([b"PiNg"], b"+PONG\r\n"),
        ([b"PING", b"hello"], b"$5\r\nhello\r\n"),
        ([b"PING", b""], b"$0\r\n\r\n"),
        ([b"PING", b"a", b"b"], b"-ERR wrong number of arguments for 'ping' command\r\n"),
    ],
)
def test_ping(command, expected):
    assert execute(command) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # the name is echoed in the case the client used
        ([b"FOO"], b"-ERR unknown command 'FOO'\r\n"),
        (
            [b"foo", b"a", b"bb"],
            b"-ERR unknown command 'foo', with args beginning with: 'a' 'bb' \r\n",
        ),
    ],
)
def test_unknown_command(command, expected):
    assert execute(command) == expected


def test_unknown_command_does_not_echo_an_unbounded_amount_of_client_data():
    reply = execute([b"FOO", b"x" * 100_000])

    assert len(reply) < 500


def test_unknown_command_with_binary_name_still_gives_a_single_line_error():
    reply = execute([b"\xff\r\n+OK"])

    assert reply.startswith(b"-ERR unknown command")
    assert reply.count(b"\r\n") == 1  # CRLF in client data can't forge extra replies
