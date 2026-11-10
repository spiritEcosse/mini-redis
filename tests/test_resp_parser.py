import asyncio

import pytest

from mini_redis import parser
from mini_redis.exceptions import ProtocolError
from mini_redis.parser import read_command


async def read_commands(data: bytes) -> list[list[bytes]]:
    """Feed data to a fresh reader, close it, and read commands until EOF."""
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    commands = []
    while (command := await read_command(reader)) is not None:
        commands.append(command)
    return commands


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"*1\r\n$4\r\nPING\r\n", [[b"PING"]]),
        (b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n", [[b"SET", b"k", b"v"]]),
        (b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$0\r\n\r\n", [[b"SET", b"k", b""]]),
        # payload is read by length, so CRLF and NUL inside it are data
        (b"*2\r\n$3\r\nGET\r\n$6\r\na\r\nb\x00c\r\n", [[b"GET", b"a\r\nb\x00c"]]),
        # pipelining: two commands arrive in one chunk
        (b"*1\r\n$4\r\nPING\r\n*1\r\n$4\r\nPING\r\n", [[b"PING"], [b"PING"]]),
        (b"*0\r\n", [[]]),
        (b"", []),
    ],
)
async def test_reads_complete_commands(data, expected):
    assert await read_commands(data) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"*1\r\n", []),
        (b"*1\r\n$4\r\nPI", []),
        (b"*2\r\n$3\r\nGET\r\n$5\r\nab", []),
        # a full command followed by a cut-off one still yields the full one
        (b"*1\r\n$4\r\nPING\r\n*1\r\n$4\r\nPI", [[b"PING"]]),
    ],
)
async def test_disconnect_mid_command_is_treated_as_end_of_stream(data, expected):
    assert await read_commands(data) == expected


async def test_command_delivered_one_byte_at_a_time():
    data = b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n"
    reader = asyncio.StreamReader()
    task = asyncio.create_task(read_command(reader))
    for index in range(len(data)):
        await asyncio.sleep(0)
        reader.feed_data(data[index : index + 1])

    assert await task == [b"SET", b"k", b"v"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b'hello "oops\r\n', "unbalanced quotes in request"),
        (b"A" * 70_000, "too big inline request"),  # no end of line within the limit
        (b"*x\r\n", "invalid multibulk length"),
        (b"*\r\n", "invalid multibulk length"),
        (b"*+1\r\n", "invalid multibulk length"),  # int() would accept this, the protocol does not
        (b"*-\r\n", "invalid multibulk length"),  # a minus sign alone is no number
        (b"*--1\r\n", "invalid multibulk length"),
        (b"*-" + b"1" * 11 + b"\r\n", "invalid multibulk length"),  # too many digits
        (b"*1\r\n\xff\r\n", "expected '$', got '\ufffd'"),  # not even text: shown as the replacement mark
        (b"*99999999\r\n", "invalid multibulk length"),  # more arguments than the limit
        (b"*1\r\n:4\r\n", "expected '$', got ':'"),  # element is not a bulk string
        (b"*1\r\n*1\r\n", "expected '$', got '*'"),
        (b"*1\r\n$x\r\n", "invalid bulk length"),
        (b"*1\r\n$\r\n", "invalid bulk length"),
        (b"*1\r\n$-1\r\n", "invalid bulk length"),
        (b"*1\r\n$999999999999\r\n", "invalid bulk length"),  # bigger than the bulk limit
        (b"*1\r\n$3\r\nabcde\r\n", "bulk string is not terminated by CRLF"),
        (b"*" + b"1" * 70_000, "too big mbulk count string"),  # header line never ends
        (b"*1\r\n$" + b"1" * 70_000, "too big bulk count string"),
    ],
)
async def test_malformed_input_raises_protocol_error(data, message):
    with pytest.raises(ProtocolError) as error:
        await read_commands(data)

    assert str(error.value) == message  # the text is what ends up in the server log


def test_a_length_of_exactly_the_digit_limit_is_accepted_and_one_more_is_not():
    ten_digits = b"9" * parser.MAX_LENGTH_DIGITS
    eleven_digits = b"9" * (parser.MAX_LENGTH_DIGITS + 1)

    assert parser._parse_length(ten_digits, 10**11, "bad") == int(ten_digits)
    with pytest.raises(ProtocolError, match="bad"):
        parser._parse_length(eleven_digits, 10**12, "bad")


async def test_command_exactly_at_the_size_limit_is_accepted(monkeypatch):
    monkeypatch.setattr(parser, "MAX_COMMAND_BYTES", 10)
    data = b"*2\r\n$5\r\naaaaa\r\n$5\r\nbbbbb\r\n"  # 5 + 5 == 10

    assert await read_commands(data) == [[b"aaaaa", b"bbbbb"]]


async def test_arguments_adding_up_past_the_size_limit_are_rejected(monkeypatch):
    monkeypatch.setattr(parser, "MAX_COMMAND_BYTES", 10)
    data = b"*2\r\n$6\r\naaaaaa\r\n$5\r\nbbbbb\r\n"  # 6 + 5 == 11

    with pytest.raises(ProtocolError):
        await read_commands(data)


async def test_oversized_value_is_rejected_before_its_payload_is_read(monkeypatch):
    monkeypatch.setattr(parser, "MAX_COMMAND_BYTES", 10)
    # no payload follows the header: if the parser tried to read it, the stream
    # would end first and read_command would return None instead of raising
    with pytest.raises(ProtocolError):
        await read_commands(b"*1\r\n$11\r\n")


async def test_a_negative_array_length_is_an_empty_command_like_in_real_redis():
    data = b"*-1\r\n*-2\r\n*-" + b"1" * 10 + b"\r\n*0\r\n*1\r\n$4\r\nPING\r\n"

    assert await read_commands(data) == [[], [], [], [], [b"PING"]]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"PING\r\n", [[b"PING"]]),
        (b"PING\n", [[b"PING"]]),  # a bare LF ends an inline line too
        (b"PING hello\r\n", [[b"PING", b"hello"]]),
        (b"SET a b\r\nGET a\r\n", [[b"SET", b"a", b"b"], [b"GET", b"a"]]),
        (b'SET q "hello world"\r\n', [[b"SET", b"q", b"hello world"]]),
        (b"\r\n\r\nPING\r\n", [[], [], [b"PING"]]),  # blank lines are empty commands
        (b"   \r\nPING\r\n", [[], [b"PING"]]),
        (b"PING\r\r\n", [[b"PING"]]),
        (b"PING\n\n", [[b"PING"], []]),  # a bare LF is a blank line too, even as the last thing sent
        # inline and RESP commands can be mixed on one connection
        (b"PING\r\n*1\r\n$4\r\nPING\r\nPING\r\n", [[b"PING"], [b"PING"], [b"PING"]]),
        (b"*1\r\n$4\r\nPING\r\nPING\r\n", [[b"PING"], [b"PING"]]),
        (b"PING " + b"x" * 60_000 + b"\r\n", [[b"PING", b"x" * 60_000]]),  # long, but within the limit
    ],
)
async def test_reads_inline_commands_like_real_redis(data, expected):
    assert await read_commands(data) == expected


async def test_a_disconnect_in_the_middle_of_an_inline_line_drops_it():
    assert await read_commands(b"PING\r\nSET a") == [[b"PING"]]
