"""Argument checking, tested on its own: no store, no clock, no replies."""

import dataclasses

import pytest

from mini_redis import requests
from mini_redis.exceptions import CommandError
from mini_redis.requests import (
    CommandInfoRequest,
    DelRequest,
    ExpireRequest,
    GetRequest,
    IncrRequest,
    Int64,
    LpushRequest,
    LrangeRequest,
    PingRequest,
    SetRequest,
    TtlRequest,
)

NOT_AN_INTEGER = "value is not an integer or out of range"
BAD_EXPIRE = "invalid expire time in 'set' command"
BAD_EXPIRE_FOR_EXPIRE = "invalid expire time in 'expire' command"


def message_of(error: pytest.ExceptionInfo[CommandError]) -> str:
    return str(error.value)


@pytest.mark.parametrize("text", [b"0", b"7", b"-12", b"9223372036854775807", b"-9223372036854775808"])
def test_int64_parse_accepts_plain_int64_numbers(text):
    assert Int64.parse(text) == int(text)


@pytest.mark.parametrize(
    "text",
    [b"", b"-", b"+1", b"01", b"-0", b" 1", b"1 ", b"1\n", b"1_0", b"\xd9\xa1", b"9223372036854775808"],
)
def test_int64_parse_rejects_everything_else(text):
    with pytest.raises(CommandError) as error:
        Int64.parse(text)

    assert message_of(error) == NOT_AN_INTEGER


def test_int64_limits_are_those_of_a_signed_64_bit_integer():
    assert (Int64.MIN, Int64.MAX) == (-(2**63), 2**63 - 1)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [([], None), ([b"hello"], b"hello"), ([b""], b"")],  # an empty message is not "no message"
)
def test_ping_request(arguments, message):
    assert PingRequest.from_arguments(arguments) == PingRequest(message)


@pytest.mark.parametrize(
    ("arguments", "keys"),
    [
        ([b"a"], (b"a",)),
        ([b"a", b"b", b"c"], (b"a", b"b", b"c")),
        ([b"a", b"a"], (b"a", b"a")),  # a repeated key is kept; the store counts it once
    ],
)
def test_del_request_holds_the_keys_in_order(arguments, keys):
    assert DelRequest.from_arguments(arguments) == DelRequest(keys)


def test_del_request_keys_are_immutable():
    arguments = [b"a", b"b"]
    request = DelRequest.from_arguments(arguments)

    arguments.append(b"c")  # changing the caller's list must not change the request

    assert request.keys == (b"a", b"b")


def test_incr_request():
    assert IncrRequest.from_arguments([b"counter"]) == IncrRequest(b"counter")


def test_get_request():
    assert GetRequest.from_arguments([b"k"]) == GetRequest(b"k")


@pytest.mark.parametrize("arguments", [[], [b"DOCS"], [b"COUNT"], [b"INFO", b"get"]])
def test_command_info_request_ignores_its_arguments(arguments):
    assert CommandInfoRequest.from_arguments(arguments) == CommandInfoRequest()


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ([b"k", b"v"], SetRequest(b"k", b"v", expire_in=None)),
        ([b"k", b"v", b"EX", b"10"], SetRequest(b"k", b"v", expire_in=10)),
        ([b"k", b"v", b"ex", b"10"], SetRequest(b"k", b"v", expire_in=10)),  # case-insensitive
        ([b"k", b"v", b"EX", b"1"], SetRequest(b"k", b"v", expire_in=1)),  # the smallest valid
        ([b"k", b"v", b"EX", b"10", b"EX", b"100"], SetRequest(b"k", b"v", expire_in=100)),
    ],
)
def test_set_request_from_valid_arguments(arguments, expected):
    assert SetRequest.from_arguments(arguments) == expected


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ([b"EX"], "syntax error"),  # EX without a number
        ([b"FOO"], "syntax error"),
        ([b"extra"], "syntax error"),
        ([b"EX", b"10", b"FOO"], "syntax error"),
        ([b"FOO", b"EX", b"abc"], "syntax error"),
        # syntax is checked before the number, as in real Redis
        ([b"EX", b"abc", b"FOO"], "syntax error"),
        ([b"EX", b"0", b"FOO"], "syntax error"),
        ([b"EX", b"abc"], NOT_AN_INTEGER),
        ([b"EX", b"1.5"], NOT_AN_INTEGER),
        ([b"EX", b"+5"], NOT_AN_INTEGER),
        ([b"EX", b"05"], NOT_AN_INTEGER),
        ([b"EX", b"-0"], NOT_AN_INTEGER),
        ([b"EX", b""], NOT_AN_INTEGER),
        ([b"EX", b"99999999999999999999"], NOT_AN_INTEGER),
        ([b"EX", b"0"], BAD_EXPIRE),
        ([b"EX", b"-1"], BAD_EXPIRE),
        ([b"EX", b"99999999999999999"], BAD_EXPIRE),
        ([b"EX", b"9223372036854775807"], BAD_EXPIRE),
        # only the last EX is checked
        ([b"EX", b"10", b"EX", b"abc"], NOT_AN_INTEGER),
        ([b"EX", b"10", b"EX", b"0"], BAD_EXPIRE),
    ],
)
def test_set_request_rejects_bad_options_with_the_same_errors_as_real_redis(options, message):
    with pytest.raises(CommandError) as error:
        SetRequest.from_arguments([b"k", b"v", *options])

    assert message_of(error) == message


def test_the_largest_accepted_expiry_is_accepted_and_one_more_is_not():
    largest = requests.MAX_EXPIRE_SECONDS

    assert SetRequest.from_arguments([b"k", b"v", b"EX", b"%d" % largest]).expire_in == largest
    with pytest.raises(CommandError) as error:
        SetRequest.from_arguments([b"k", b"v", b"EX", b"%d" % (largest + 1)])
    assert message_of(error) == BAD_EXPIRE


@pytest.mark.parametrize("expire_in", [0, -1, requests.MAX_EXPIRE_SECONDS + 1])
def test_a_set_request_cannot_be_built_with_an_impossible_expiry(expire_in):
    with pytest.raises(CommandError) as error:
        SetRequest(b"k", b"v", expire_in=expire_in)

    assert message_of(error) == BAD_EXPIRE


@pytest.mark.parametrize("expire_in", [None, 1, requests.MAX_EXPIRE_SECONDS])
def test_a_set_request_can_be_built_with_a_possible_expiry(expire_in):
    assert SetRequest(b"k", b"v", expire_in=expire_in).expire_in == expire_in


def test_requests_are_immutable():
    request = SetRequest(b"k", b"v", expire_in=None)

    with pytest.raises(dataclasses.FrozenInstanceError):
        request.expire_in = 5  # type: ignore[misc]


@pytest.mark.parametrize(
    ("seconds_text", "seconds"),
    [
        (b"100", 100),
        (b"1", 1),
        (b"0", 0),  # not an error: the key is removed
        (b"-1", -1),
        (b"%d" % requests.MAX_EXPIRE_SECONDS, requests.MAX_EXPIRE_SECONDS),
        (b"%d" % -requests.MAX_EXPIRE_SECONDS, -requests.MAX_EXPIRE_SECONDS),
    ],
)
def test_expire_request_from_valid_arguments(seconds_text, seconds):
    assert ExpireRequest.from_arguments([b"k", seconds_text]) == ExpireRequest(b"k", seconds)


@pytest.mark.parametrize(
    ("seconds_text", "message"),
    [
        (b"abc", NOT_AN_INTEGER),
        (b"1.5", NOT_AN_INTEGER),
        (b"+5", NOT_AN_INTEGER),
        (b"05", NOT_AN_INTEGER),
        (b"", NOT_AN_INTEGER),
        (b"99999999999999999999", NOT_AN_INTEGER),
        (b"%d" % (requests.MAX_EXPIRE_SECONDS + 1), BAD_EXPIRE_FOR_EXPIRE),
        (b"%d" % (-requests.MAX_EXPIRE_SECONDS - 1), BAD_EXPIRE_FOR_EXPIRE),
        (b"9223372036854775807", BAD_EXPIRE_FOR_EXPIRE),
        (b"-9223372036854775808", BAD_EXPIRE_FOR_EXPIRE),
    ],
)
def test_expire_request_rejects_bad_seconds_with_the_same_errors_as_real_redis(
    seconds_text, message
):
    with pytest.raises(CommandError) as error:
        ExpireRequest.from_arguments([b"k", seconds_text])

    assert message_of(error) == message


@pytest.mark.parametrize("seconds", [requests.MAX_EXPIRE_SECONDS + 1, -requests.MAX_EXPIRE_SECONDS - 1])
def test_an_expire_request_cannot_be_built_with_seconds_out_of_range(seconds):
    with pytest.raises(CommandError) as error:
        ExpireRequest(b"k", seconds)

    assert message_of(error) == BAD_EXPIRE_FOR_EXPIRE


def test_ttl_request():
    assert TtlRequest.from_arguments([b"k"]) == TtlRequest(b"k")


def test_key_only_requests_are_distinct_types_even_with_the_same_key():
    # a GET request must never be mistaken for an INCR or TTL request
    requests_for_k = [GetRequest(b"k"), IncrRequest(b"k"), TtlRequest(b"k")]

    assert len({type(request) for request in requests_for_k}) == 3
    assert GetRequest(b"k") != IncrRequest(b"k")
    assert GetRequest(b"k") == GetRequest(b"k")


def test_lpush_takes_a_key_and_the_values_in_the_order_given():
    request = LpushRequest.from_arguments([b"k", b"a", b"b"])

    assert request == LpushRequest(b"k", (b"a", b"b"))


def test_lpush_values_are_kept_as_a_tuple_so_the_request_cannot_change():
    request = LpushRequest.from_arguments([b"k", b"a"])

    with pytest.raises(dataclasses.FrozenInstanceError):
        request.values = (b"z",)  # type: ignore[misc]
    assert isinstance(request.values, tuple)


def test_lrange_request_reads_the_two_positions_as_integers():
    assert LrangeRequest.from_arguments([b"k", b"0", b"-1"]) == LrangeRequest(b"k", 0, -1)


@pytest.mark.parametrize(
    "arguments",
    [
        [b"k", b"a", b"1"],
        [b"k", b"1", b"b"],
        [b"k", b"+1", b"2"],
        [b"k", b"1", b"9223372036854775808"],
        [b"k", b"-9223372036854775809", b"1"],
    ],
)
def test_lrange_request_rejects_positions_that_are_not_integers_like_real_redis(arguments):
    with pytest.raises(CommandError) as error:
        LrangeRequest.from_arguments(arguments)

    assert message_of(error) == NOT_AN_INTEGER


def test_lrange_request_accepts_the_largest_and_smallest_integers():
    request = LrangeRequest.from_arguments([b"k", b"-9223372036854775808", b"9223372036854775807"])

    assert (request.start, request.stop) == (Int64.MIN, Int64.MAX)
