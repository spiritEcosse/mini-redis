import pytest

from mini_redis import commands
from mini_redis.commands import CommandSpec, execute
from mini_redis.exceptions import CommandError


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
def test_ping(store, command, expected):
    assert execute(store, command) == expected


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
def test_unknown_command(store, command, expected):
    assert execute(store, command) == expected


def test_unknown_command_does_not_echo_an_unbounded_amount_of_client_data(store):
    reply = execute(store, [b"FOO", b"x" * 100_000])

    assert len(reply) < 500


def test_unknown_command_with_binary_name_still_gives_a_single_line_error(store):
    reply = execute(store, [b"\xff\r\n+OK"])

    assert reply.startswith(b"-ERR unknown command")
    assert reply.count(b"\r\n") == 1  # CRLF in client data can't forge extra replies


@pytest.mark.parametrize(
    "command",
    [[b"COMMAND"], [b"command", b"DOCS"], [b"COMMAND", b"COUNT"]],
)
def test_command_replies_with_an_empty_array(store, command):
    # redis-cli sends `COMMAND DOCS` on startup to build its hints
    assert execute(store, command) == b"*0\r\n"


def test_arity_is_checked_before_the_handler_runs(store, monkeypatch):
    calls = []

    def handler(store, args):
        calls.append(args)
        return b"+OK\r\n"

    monkeypatch.setitem(commands.COMMANDS, b"TWO", CommandSpec(handler, min_args=2, max_args=2))

    too_few = execute(store, [b"Two", b"a"])
    too_many = execute(store, [b"two", b"a", b"b", b"c"])
    exact = execute(store, [b"two", b"a", b"b"])

    assert too_few == b"-ERR wrong number of arguments for 'two' command\r\n"
    assert too_many == too_few
    assert exact == b"+OK\r\n"
    assert calls == [[b"a", b"b"]]  # the handler ran only for the exact count


def test_command_without_an_upper_bound_accepts_any_number_of_arguments(store, monkeypatch):
    def count_arguments(store, args):
        return b":%d\r\n" % len(args)

    monkeypatch.setitem(commands.COMMANDS, b"ANY", CommandSpec(count_arguments, min_args=1))

    assert execute(store, [b"any"]) == b"-ERR wrong number of arguments for 'any' command\r\n"
    assert execute(store, [b"any", *([b"x"] * 50)]) == b":50\r\n"


def test_a_failing_handler_gives_an_error_reply_and_logs_the_traceback(store, monkeypatch, caplog):
    def boom(store, args):
        raise ZeroDivisionError("bug in the handler")

    monkeypatch.setitem(commands.COMMANDS, b"BOOM", CommandSpec(boom))

    reply = execute(store, [b"boom"])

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
def test_unknown_command_echo_of_long_arguments_is_cut_like_real_redis(store, args, echoed):
    reply = execute(store, [b"FOO", *args])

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
        CommandSpec(lambda store, args: b"", min_args=min_args, max_args=max_args)


@pytest.mark.parametrize(
    ("min_args", "max_args"),
    [(0, None), (0, 0), (2, 2), (1, 5)],
)
def test_command_spec_accepts_valid_argument_counts(min_args, max_args):
    spec = CommandSpec(lambda store, args: b"", min_args=min_args, max_args=max_args)

    assert (spec.min_args, spec.max_args) == (min_args, max_args)


def test_set_stores_the_value_and_replies_ok(store):
    reply = execute(store, [b"SET", b"k", b"v"])

    assert reply == b"+OK\r\n"
    assert store.get(b"k") == b"v"


def test_get_returns_the_value_as_a_bulk_string(store):
    execute(store, [b"SET", b"k", b"hello"])

    assert execute(store, [b"GET", b"k"]) == b"$5\r\nhello\r\n"


def test_get_of_a_missing_key_is_the_null_bulk_string(store):
    assert execute(store, [b"GET", b"nope"]) == b"$-1\r\n"


def test_get_of_an_empty_value_is_not_null(store):
    execute(store, [b"SET", b"k", b""])

    assert execute(store, [b"GET", b"k"]) == b"$0\r\n\r\n"


def test_set_replaces_an_existing_value(store):
    execute(store, [b"SET", b"k", b"old"])
    execute(store, [b"set", b"k", b"new"])  # command names are case-insensitive

    assert execute(store, [b"get", b"k"]) == b"$3\r\nnew\r\n"


def test_keys_are_case_sensitive(store):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"GET", b"K"]) == b"$-1\r\n"


def test_values_are_binary_safe(store):
    execute(store, [b"SET", b"k", b"a\r\nb\x00c"])

    assert execute(store, [b"GET", b"k"]) == b"$6\r\na\r\nb\x00c\r\n"


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ([b"SET"], "set"),
        ([b"SET", b"k"], "set"),
        ([b"GET"], "get"),
        ([b"GET", b"a", b"b"], "get"),
    ],
)
def test_set_and_get_check_their_argument_count(store, command, name):
    reply = execute(store, command)

    assert reply == f"-ERR wrong number of arguments for '{name}' command\r\n".encode()
    assert store.get(b"k") is None  # a rejected SET stores nothing


def test_set_with_ex_expires_the_key_after_that_many_seconds(store, clock):
    assert execute(store, [b"SET", b"k", b"v", b"EX", b"10"]) == b"+OK\r\n"

    clock.advance(9)
    assert execute(store, [b"GET", b"k"]) == b"$1\r\nv\r\n"

    clock.advance(2)
    assert execute(store, [b"GET", b"k"]) == b"$-1\r\n"


def test_the_smallest_valid_expiry_is_one_second(store, clock):
    assert execute(store, [b"SET", b"k", b"v", b"EX", b"1"]) == b"+OK\r\n"

    clock.advance(2)
    assert execute(store, [b"GET", b"k"]) == b"$-1\r\n"


def test_the_ex_option_is_case_insensitive(store, clock):
    execute(store, [b"SET", b"k", b"v", b"ex", b"10"])

    clock.advance(11)
    assert execute(store, [b"GET", b"k"]) == b"$-1\r\n"


def test_a_plain_set_after_set_with_ex_removes_the_expiry(store, clock):
    execute(store, [b"SET", b"k", b"v", b"EX", b"10"])
    execute(store, [b"SET", b"k", b"v2"])

    clock.advance(1000)
    assert execute(store, [b"GET", b"k"]) == b"$2\r\nv2\r\n"


def test_when_ex_is_given_twice_the_last_one_wins(store, clock):
    execute(store, [b"SET", b"k", b"v", b"EX", b"10", b"EX", b"100"])

    clock.advance(50)
    assert execute(store, [b"GET", b"k"]) == b"$1\r\nv\r\n"


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ([b"FOO"], "syntax error"),
        ([b"EX", b"abc"], "value is not an integer or out of range"),
        ([b"EX", b"0"], "invalid expire time in 'set' command"),
    ],
)
def test_a_set_with_bad_options_gets_the_error_and_stores_nothing(store, options, message):
    # every case of the argument checking is in test_requests.py; this is the wiring
    reply = execute(store, [b"SET", b"k", b"v", *options])

    assert reply == f"-ERR {message}\r\n".encode()
    assert store.get(b"k") is None


def test_a_handler_can_reject_a_call_with_a_client_error(store, monkeypatch, caplog):
    def picky(store, args):
        raise CommandError("too picky")

    monkeypatch.setitem(commands.COMMANDS, b"PICKY", CommandSpec(picky))

    reply = execute(store, [b"picky"])

    assert reply == b"-ERR too picky\r\n"
    assert caplog.records == []  # the client's mistake, not a bug: nothing is logged


def test_del_removes_the_key_and_replies_with_the_count(store):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"DEL", b"k"]) == b":1\r\n"
    assert execute(store, [b"GET", b"k"]) == b"$-1\r\n"


def test_del_of_a_missing_key_replies_zero(store):
    assert execute(store, [b"del", b"nope"]) == b":0\r\n"  # command names are case-insensitive


def test_del_counts_only_the_keys_that_existed(store):
    execute(store, [b"SET", b"a", b"1"])
    execute(store, [b"SET", b"b", b"2"])

    assert execute(store, [b"DEL", b"a", b"missing", b"b"]) == b":2\r\n"


def test_del_with_the_same_key_twice_counts_it_once(store):
    execute(store, [b"SET", b"a", b"1"])

    assert execute(store, [b"DEL", b"a", b"a"]) == b":1\r\n"


def test_del_of_an_expired_key_replies_zero(store, clock):
    execute(store, [b"SET", b"k", b"v", b"EX", b"1"])
    clock.advance(2)

    assert execute(store, [b"DEL", b"k"]) == b":0\r\n"


def test_del_needs_at_least_one_key(store):
    assert execute(store, [b"DEL"]) == b"-ERR wrong number of arguments for 'del' command\r\n"


@pytest.mark.parametrize(
    ("min_args", "max_args", "count", "accepted"),
    [
        (2, 2, 1, False),  # one too few
        (2, 2, 2, True),  # exactly right
        (2, 2, 3, False),  # one too many
        (1, None, 0, False),
        (1, None, 1, True),
        (1, None, 1000, True),  # no upper limit
        (0, 1, 0, True),
        (0, 1, 1, True),
        (0, 1, 2, False),
    ],
)
def test_command_spec_accepts_only_argument_counts_within_its_bounds(
    min_args, max_args, count, accepted
):
    spec = CommandSpec(lambda store, args: b"", min_args=min_args, max_args=max_args)

    assert spec.accepts(count) is accepted


def test_incr_of_a_missing_key_starts_from_zero(store):
    assert execute(store, [b"INCR", b"n"]) == b":1\r\n"
    assert execute(store, [b"incr", b"n"]) == b":2\r\n"  # command names are case-insensitive
    assert execute(store, [b"GET", b"n"]) == b"$1\r\n2\r\n"  # stored as text, like any value


def test_incr_adds_one_to_a_number_set_by_the_client(store):
    execute(store, [b"SET", b"n", b"-5"])

    assert execute(store, [b"INCR", b"n"]) == b":-4\r\n"


@pytest.mark.parametrize(
    "stored",
    [b"abc", b"", b" 1", b"01", b"+5", b"1.5", b"99999999999999999999", b"-0"],
)
def test_incr_of_a_value_that_is_not_an_integer_is_an_error_and_changes_nothing(store, stored):
    execute(store, [b"SET", b"n", stored])

    reply = execute(store, [b"INCR", b"n"])

    assert reply == b"-ERR value is not an integer or out of range\r\n"
    assert store.get(b"n") == stored


def test_incr_at_the_largest_integer_is_an_overflow_error_and_changes_nothing(store):
    execute(store, [b"SET", b"n", b"9223372036854775806"])

    assert execute(store, [b"INCR", b"n"]) == b":9223372036854775807\r\n"  # still fits
    reply = execute(store, [b"INCR", b"n"])

    assert reply == b"-ERR increment or decrement would overflow\r\n"
    assert store.get(b"n") == b"9223372036854775807"


def test_incr_of_the_smallest_integer_works(store):
    execute(store, [b"SET", b"n", b"-9223372036854775808"])

    assert execute(store, [b"INCR", b"n"]) == b":-9223372036854775807\r\n"


def test_incr_keeps_the_expiry_of_the_key(store, clock):
    execute(store, [b"SET", b"n", b"5", b"EX", b"10"])

    execute(store, [b"INCR", b"n"])

    clock.advance(9)
    assert execute(store, [b"GET", b"n"]) == b"$1\r\n6\r\n"
    clock.advance(2)
    assert execute(store, [b"GET", b"n"]) == b"$-1\r\n"


def test_incr_of_an_expired_key_starts_over_with_no_expiry(store, clock):
    execute(store, [b"SET", b"n", b"41", b"EX", b"1"])
    clock.advance(2)

    assert execute(store, [b"INCR", b"n"]) == b":1\r\n"

    clock.advance(1000)
    assert execute(store, [b"GET", b"n"]) == b"$1\r\n1\r\n"


@pytest.mark.parametrize("command", [[b"INCR"], [b"INCR", b"a", b"b"]])
def test_incr_takes_exactly_one_key(store, command):
    assert execute(store, command) == b"-ERR wrong number of arguments for 'incr' command\r\n"


@pytest.mark.parametrize("name", sorted(commands.COMMANDS))
@pytest.mark.parametrize("count", range(6))
def test_every_command_handles_every_argument_count_without_an_internal_error(store, name, count):
    # The table's bounds and each request's parsing must agree: a count the table lets
    # through has to be one the parser copes with, or the client would get "internal error".
    reply = execute(store, [name, *([b"x"] * count)])

    if commands.COMMANDS[name].accepts(count):
        assert reply != b"-ERR internal error\r\n"
    else:
        assert reply.startswith(b"-ERR wrong number of arguments for ")


def test_expire_sets_a_deadline_on_an_existing_key(store, clock):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"EXPIRE", b"k", b"10"]) == b":1\r\n"

    clock.advance(9)
    assert execute(store, [b"GET", b"k"]) == b"$1\r\nv\r\n"
    clock.advance(2)
    assert execute(store, [b"GET", b"k"]) == b"$-1\r\n"


def test_expire_of_a_missing_key_replies_zero(store):
    assert execute(store, [b"expire", b"nope", b"10"]) == b":0\r\n"  # case-insensitive name


def test_expire_replaces_the_deadline_of_set_with_ex(store, clock):
    execute(store, [b"SET", b"k", b"v", b"EX", b"100"])

    execute(store, [b"EXPIRE", b"k", b"50"])

    assert execute(store, [b"TTL", b"k"]) == b":50\r\n"


@pytest.mark.parametrize("seconds", [b"0", b"-1", b"-9223372036854775"])
def test_expire_with_seconds_not_above_zero_removes_the_key(store, seconds):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"EXPIRE", b"k", seconds]) == b":1\r\n"
    assert execute(store, [b"GET", b"k"]) == b"$-1\r\n"
    assert execute(store, [b"TTL", b"k"]) == b":-2\r\n"


def test_expire_with_zero_on_a_missing_key_replies_zero(store):
    assert execute(store, [b"EXPIRE", b"nope", b"0"]) == b":0\r\n"


@pytest.mark.parametrize(
    ("seconds", "message"),
    [
        (b"abc", "value is not an integer or out of range"),
        (b"9223372036854775807", "invalid expire time in 'expire' command"),
    ],
)
@pytest.mark.parametrize("key_exists", [True, False])
def test_expire_with_bad_seconds_is_an_error_even_for_a_missing_key_and_changes_nothing(
    store, seconds, message, key_exists
):
    if key_exists:
        execute(store, [b"SET", b"k", b"v", b"EX", b"100"])

    reply = execute(store, [b"EXPIRE", b"k", seconds])

    assert reply == f"-ERR {message}\r\n".encode()
    assert execute(store, [b"TTL", b"k"]) == (b":100\r\n" if key_exists else b":-2\r\n")


@pytest.mark.parametrize("command", [[b"EXPIRE"], [b"EXPIRE", b"k"], [b"EXPIRE", b"k", b"1", b"2"]])
def test_expire_takes_a_key_and_seconds(store, command):
    assert execute(store, command) == b"-ERR wrong number of arguments for 'expire' command\r\n"


def test_ttl_of_a_missing_key_is_minus_two(store):
    assert execute(store, [b"TTL", b"nope"]) == b":-2\r\n"


def test_ttl_of_a_key_without_expiry_is_minus_one(store):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"ttl", b"k"]) == b":-1\r\n"  # case-insensitive name


def test_ttl_counts_down(store, clock):
    execute(store, [b"SET", b"k", b"v", b"EX", b"100"])
    assert execute(store, [b"TTL", b"k"]) == b":100\r\n"

    clock.advance(30)
    assert execute(store, [b"TTL", b"k"]) == b":70\r\n"


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        (0.4, 10),  # 9.6 s left rounds up to 10, like Redis
        (0.5, 10),  # exactly 9.5 s left: halves round up
        (0.501, 9),  # 9.499 s left rounds down
        (9.7, 0),  # 0.3 s left is still alive and reads 0, not -2
        (10, 0),  # exactly at the deadline the key still exists
    ],
)
def test_ttl_rounds_to_the_nearest_second_like_real_redis(store, clock, elapsed, expected):
    execute(store, [b"SET", b"k", b"v", b"EX", b"10"])

    clock.advance(elapsed)

    assert execute(store, [b"TTL", b"k"]) == f":{expected}\r\n".encode()


def test_ttl_of_a_key_that_ran_out_is_minus_two(store, clock):
    execute(store, [b"SET", b"k", b"v", b"EX", b"1"])
    clock.advance(2)

    assert execute(store, [b"TTL", b"k"]) == b":-2\r\n"


def test_a_plain_set_clears_the_ttl(store):
    execute(store, [b"SET", b"k", b"v", b"EX", b"100"])
    execute(store, [b"SET", b"k", b"w"])

    assert execute(store, [b"TTL", b"k"]) == b":-1\r\n"


def test_incr_keeps_the_ttl(store):
    execute(store, [b"SET", b"n", b"1", b"EX", b"100"])
    execute(store, [b"INCR", b"n"])

    assert execute(store, [b"TTL", b"n"]) == b":100\r\n"


@pytest.mark.parametrize("command", [[b"TTL"], [b"TTL", b"a", b"b"]])
def test_ttl_takes_exactly_one_key(store, command):
    assert execute(store, command) == b"-ERR wrong number of arguments for 'ttl' command\r\n"


def test_expire_with_one_second_keeps_the_key_for_a_second(store, clock):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"EXPIRE", b"k", b"1"]) == b":1\r\n"

    assert execute(store, [b"GET", b"k"]) == b"$1\r\nv\r\n"
    clock.advance(2)
    assert execute(store, [b"GET", b"k"]) == b"$-1\r\n"


def test_lpush_replies_with_the_length_of_the_list(store):
    assert execute(store, [b"LPUSH", b"k", b"a", b"b", b"c"]) == b":3\r\n"
    assert execute(store, [b"lpush", b"k", b"d"]) == b":4\r\n"
    assert store.get_list(b"k") == (b"d", b"c", b"b", b"a")


@pytest.mark.parametrize("command", [[b"LPUSH"], [b"LPUSH", b"k"]])
def test_lpush_needs_a_key_and_at_least_one_value(store, command):
    assert execute(store, command) == b"-ERR wrong number of arguments for 'lpush' command\r\n"


WRONGTYPE = b"-WRONGTYPE Operation against a key holding the wrong kind of value\r\n"


def test_get_and_incr_of_a_list_are_wrongtype_errors_and_change_nothing(store):
    execute(store, [b"LPUSH", b"k", b"1"])

    assert execute(store, [b"GET", b"k"]) == WRONGTYPE
    assert execute(store, [b"INCR", b"k"]) == WRONGTYPE
    assert store.get_list(b"k") == (b"1",)


def test_lpush_onto_a_string_is_a_wrongtype_error_and_changes_nothing(store):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"LPUSH", b"k", b"x"]) == WRONGTYPE
    assert store.get(b"k") == b"v"


def test_set_replaces_a_list_and_del_expire_ttl_work_on_it(store):
    execute(store, [b"LPUSH", b"l", b"a"])

    assert execute(store, [b"EXPIRE", b"l", b"50"]) == b":1\r\n"
    assert execute(store, [b"TTL", b"l"]) == b":50\r\n"
    assert execute(store, [b"DEL", b"l"]) == b":1\r\n"

    execute(store, [b"LPUSH", b"l", b"a"])
    assert execute(store, [b"SET", b"l", b"v"]) == b"+OK\r\n"
    assert execute(store, [b"GET", b"l"]) == b"$1\r\nv\r\n"


def test_lpush_keeps_the_ttl_of_the_list(store):
    execute(store, [b"LPUSH", b"l", b"a"])
    execute(store, [b"EXPIRE", b"l", b"100"])

    execute(store, [b"LPUSH", b"l", b"b"])

    assert execute(store, [b"TTL", b"l"]) == b":100\r\n"


def test_lrange_replies_with_an_array_of_the_elements(store):
    execute(store, [b"LPUSH", b"k", b"c", b"b", b"a"])  # the list is a b c

    assert execute(store, [b"LRANGE", b"k", b"0", b"-1"]) == b"*3\r\n$1\r\na\r\n$1\r\nb\r\n$1\r\nc\r\n"
    assert execute(store, [b"lrange", b"k", b"1", b"1"]) == b"*1\r\n$1\r\nb\r\n"


def test_lrange_of_nothing_is_an_empty_array(store):
    execute(store, [b"LPUSH", b"k", b"a"])

    assert execute(store, [b"LRANGE", b"nope", b"0", b"-1"]) == b"*0\r\n"
    assert execute(store, [b"LRANGE", b"k", b"5", b"10"]) == b"*0\r\n"


def test_lrange_of_a_string_is_a_wrongtype_error(store):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"LRANGE", b"k", b"0", b"-1"]) == WRONGTYPE


def test_lrange_checks_the_numbers_before_the_type_like_real_redis(store):
    execute(store, [b"SET", b"k", b"v"])

    assert execute(store, [b"LRANGE", b"k", b"a", b"1"]) == (
        b"-ERR value is not an integer or out of range\r\n"
    )


@pytest.mark.parametrize("command", [[b"LRANGE"], [b"LRANGE", b"k", b"1"], [b"LRANGE", b"k", b"1", b"2", b"3"]])
def test_lrange_takes_exactly_a_key_and_two_positions(store, command):
    assert execute(store, command) == b"-ERR wrong number of arguments for 'lrange' command\r\n"
