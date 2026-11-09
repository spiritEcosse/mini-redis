import pytest

from mini_redis import commands
from mini_redis.commands import CommandSpec, execute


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


@pytest.mark.parametrize(
    "command",
    [[b"COMMAND"], [b"command", b"DOCS"], [b"COMMAND", b"COUNT"]],
)
def test_command_replies_with_an_empty_array(command):
    # redis-cli sends `COMMAND DOCS` on startup to build its hints
    assert execute(command) == b"*0\r\n"


def test_arity_is_checked_before_the_handler_runs(monkeypatch):
    calls = []

    def handler(args):
        calls.append(args)
        return b"+OK\r\n"

    monkeypatch.setitem(commands.COMMANDS, b"TWO", CommandSpec(handler, min_args=2, max_args=2))

    too_few = execute([b"Two", b"a"])
    too_many = execute([b"two", b"a", b"b", b"c"])
    exact = execute([b"two", b"a", b"b"])

    assert too_few == b"-ERR wrong number of arguments for 'two' command\r\n"
    assert too_many == too_few
    assert exact == b"+OK\r\n"
    assert calls == [[b"a", b"b"]]  # the handler ran only for the exact count


def test_command_without_an_upper_bound_accepts_any_number_of_arguments(monkeypatch):
    def count_arguments(args):
        return b":%d\r\n" % len(args)

    monkeypatch.setitem(commands.COMMANDS, b"ANY", CommandSpec(count_arguments, min_args=1))

    assert execute([b"any"]) == b"-ERR wrong number of arguments for 'any' command\r\n"
    assert execute([b"any", *([b"x"] * 50)]) == b":50\r\n"


def test_a_failing_handler_gives_an_error_reply_and_logs_the_traceback(monkeypatch, caplog):
    def boom(args):
        raise ZeroDivisionError("bug in the handler")

    monkeypatch.setitem(commands.COMMANDS, b"BOOM", CommandSpec(boom))

    reply = execute([b"boom"])

    assert reply == b"-ERR internal error\r\n"
    assert "ZeroDivisionError" in caplog.text  # the detail stays in the server log
    assert [record.getMessage() for record in caplog.records] == ["command b'BOOM' failed"]


@pytest.mark.parametrize(
    ("args", "echoed"),
    [
        # one argument longer than the limit is cut but keeps its closing quote
        ([b"a" * 300], b"'" + b"a" * 128 + b"' "),
        # the second argument gets only the room that is left: 128 - 103 = 25
        ([b"a" * 100, b"b" * 300], b"'" + b"a" * 100 + b"' '" + b"b" * 25 + b"' "),
        # once the limit is reached, later arguments are not shown at all
        ([b"a" * 300, b"c"], b"'" + b"a" * 128 + b"' "),
        # exactly full (125 + the 3 quote/space characters == 128): nothing more is shown
        ([b"a" * 125, b"c"], b"'" + b"a" * 125 + b"' "),
    ],
)
def test_unknown_command_echo_of_long_arguments_is_cut_like_real_redis(args, echoed):
    reply = execute([b"FOO", *args])

    assert reply == b"-ERR unknown command 'FOO', with args beginning with: " + echoed + b"\r\n"


@pytest.mark.parametrize(
    ("min_args", "max_args"),
    [
        (3, 1),  # nothing could satisfy both bounds
        (-1, None),  # a negative count is meaningless
        (0, -1),
    ],
)
def test_command_spec_rejects_impossible_argument_counts(min_args, max_args):
    with pytest.raises(ValueError, match=f"min_args={min_args}, max_args={max_args}"):
        CommandSpec(lambda args: b"", min_args=min_args, max_args=max_args)


@pytest.mark.parametrize(
    ("min_args", "max_args"),
    [(0, None), (0, 0), (2, 2), (1, 5)],
)
def test_command_spec_accepts_valid_argument_counts(min_args, max_args):
    spec = CommandSpec(lambda args: b"", min_args=min_args, max_args=max_args)

    assert (spec.min_args, spec.max_args) == (min_args, max_args)
