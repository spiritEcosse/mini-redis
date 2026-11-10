import pytest

from mini_redis import parser
from mini_redis.exceptions import ProtocolError
from mini_redis.parser import CommandParser


@pytest.fixture(params=["quick way", "careful way only"], autouse=True)
def parsing_way(request, monkeypatch):
    """Every test here runs twice: as the server runs, and with the quick way for arrays switched off."""
    if request.param == "careful way only":
        monkeypatch.setattr(parser, "_FAST_ARRAY", lambda _buffer, _position: None)


def read_commands(data: bytes, chunk_size: int | None = None) -> list[list[bytes]]:
    """Feed the data to a fresh parser, all at once or in pieces, and collect the commands."""
    command_parser = CommandParser()
    size = chunk_size or max(len(data), 1)
    commands: list[list[bytes]] = []
    for start in range(0, len(data), size):
        commands.extend(command_parser.feed(data[start : start + size]))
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
def test_reads_complete_commands(data, expected):
    assert read_commands(data) == expected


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
def test_a_command_that_is_not_complete_yet_is_not_returned(data, expected):
    assert read_commands(data) == expected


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
def test_malformed_input_raises_protocol_error(data, message):
    with pytest.raises(ProtocolError) as error:
        read_commands(data)

    assert str(error.value) == message  # the text is what ends up in the server log


def test_a_length_of_exactly_the_digit_limit_is_accepted_and_one_more_is_not():
    ten_digits = b"9" * parser.MAX_LENGTH_DIGITS
    eleven_digits = b"9" * (parser.MAX_LENGTH_DIGITS + 1)

    assert parser._parse_length(ten_digits, 10**11, "bad") == int(ten_digits)
    with pytest.raises(ProtocolError, match="bad"):
        parser._parse_length(eleven_digits, 10**12, "bad")


def test_command_exactly_at_the_size_limit_is_accepted(monkeypatch):
    monkeypatch.setattr(parser, "MAX_COMMAND_BYTES", 10)
    data = b"*2\r\n$5\r\naaaaa\r\n$5\r\nbbbbb\r\n"  # 5 + 5 == 10

    assert read_commands(data) == [[b"aaaaa", b"bbbbb"]]


def test_arguments_adding_up_past_the_size_limit_are_rejected(monkeypatch):
    monkeypatch.setattr(parser, "MAX_COMMAND_BYTES", 10)
    data = b"*2\r\n$6\r\naaaaaa\r\n$5\r\nbbbbb\r\n"  # 6 + 5 == 11

    with pytest.raises(ProtocolError):
        read_commands(data)


def test_oversized_value_is_rejected_before_its_payload_is_read(monkeypatch):
    monkeypatch.setattr(parser, "MAX_COMMAND_BYTES", 10)
    # no payload follows the header: if the parser tried to read it, the stream
    # would end first and read_command would return None instead of raising
    with pytest.raises(ProtocolError):
        read_commands(b"*1\r\n$11\r\n")


def test_a_negative_array_length_is_an_empty_command_like_in_real_redis():
    data = b"*-1\r\n*-2\r\n*-" + b"1" * 10 + b"\r\n*0\r\n*1\r\n$4\r\nPING\r\n"

    assert read_commands(data) == [[], [], [], [], [b"PING"]]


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
def test_reads_inline_commands_like_real_redis(data, expected):
    assert read_commands(data) == expected


def test_a_disconnect_in_the_middle_of_an_inline_line_drops_it():
    assert read_commands(b"PING\r\nSET a") == [[b"PING"]]


VALID_INPUTS = [
    b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n",
    b"*2\r\n$3\r\nGET\r\n$6\r\na\r\nb\x00c\r\n",  # CRLF inside a value is data
    b"*1\r\n$4\r\nPING\r\n*1\r\n$4\r\nPING\r\n",
    b'PING\r\nSET q "hello world"\r\n\r\n*0\r\n*-1\r\n',
    b"PING\r\n*1\r\n$4\r\nPING\r\nPING\n",
]


@pytest.mark.parametrize("data", VALID_INPUTS)
@pytest.mark.parametrize("chunk_size", [1, 2, 3, 5, 7, 64])
def test_the_commands_do_not_depend_on_how_the_bytes_are_split_up(data, chunk_size):
    assert read_commands(data, chunk_size) == read_commands(data)
    assert read_commands(data)  # and the input is not trivially empty


@pytest.mark.parametrize("chunk_size", [1, 3, 7])
@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"*x\r\n", "invalid multibulk length"),
        (b"*1\r\n:4\r\n", "expected '$', got ':'"),
        (b"*1\r\n$x\r\n", "invalid bulk length"),
        (b"*1\r\n$3\r\nabcde\r\n", "bulk string is not terminated by CRLF"),
        (b'hello "oops\r\n', "unbalanced quotes in request"),
    ],
)
def test_a_protocol_error_is_found_however_the_bytes_are_split_up(data, message, chunk_size):
    with pytest.raises(ProtocolError) as error:
        read_commands(data, chunk_size)

    assert str(error.value) == message


def test_commands_before_a_protocol_error_are_still_returned():
    command_parser = CommandParser()
    commands = []

    with pytest.raises(ProtocolError):
        for command in command_parser.feed(b"PING\r\n*1\r\n$4\r\nPING\r\n*x\r\n"):
            commands.append(command)

    assert commands == [[b"PING"], [b"PING"]]


def test_a_command_split_across_feeds_is_returned_by_the_feed_that_completes_it():
    command_parser = CommandParser()

    assert list(command_parser.feed(b"*2\r\n$3\r\nGET\r\n$5\r\nab")) == []
    assert list(command_parser.feed(b"cde")) == []
    assert list(command_parser.feed(b"\r\n*1\r\n$4\r\nPI")) == [[b"GET", b"abcde"]]
    assert list(command_parser.feed(b"NG\r\n")) == [[b"PING"]]


def test_the_parser_keeps_only_the_part_of_the_input_it_has_not_used_yet():
    command_parser = CommandParser()

    list(command_parser.feed(b"*1\r\n$4\r\nPING\r\n*1\r\n$4\r\nPI"))

    # the first command is gone, and so is the `*1` of the second: it is remembered as state
    assert bytes(command_parser._buffer) == b"$4\r\nPI"  # private on purpose: nothing leaks
    assert list(command_parser.feed(b"NG\r\n")) == [[b"PING"]]


def test_a_big_value_in_many_small_pieces_is_returned_whole():
    value = bytes(range(256)) * 400  # 100 KB, more than the header-line limit
    data = b"*2\r\n$3\r\nSET\r\n$%d\r\n" % len(value) + value + b"\r\n"

    assert read_commands(data, 997) == [[b"SET", value]]


def test_the_line_limit_is_measured_from_the_start_of_each_command_not_the_buffer():
    first = b"PING " + b"a" * 30_000 + b"\r\n"
    second = b"PING " + b"b" * 40_000 + b"\r\n"  # each is under the limit, together they are over it

    assert read_commands(first + second) == [[b"PING", b"a" * 30_000], [b"PING", b"b" * 40_000]]


def test_a_second_command_still_waiting_for_its_line_end_is_not_mistaken_for_a_long_line():
    command_parser = CommandParser()
    first = b"PING " + b"a" * 30_000 + b"\r\n"
    unfinished = b"PING " + b"b" * 40_000  # no line end yet

    assert list(command_parser.feed(first + unfinished)) == [[b"PING", b"a" * 30_000]]
    assert list(command_parser.feed(b"\r\n")) == [[b"PING", b"b" * 40_000]]


def test_a_line_of_exactly_the_limit_is_accepted_and_one_byte_more_is_not():
    limit = parser.MAX_LINE_BYTES

    assert read_commands(b"A" * limit + b"\n") == [[b"A" * limit]]
    with pytest.raises(ProtocolError, match="too big inline request"):
        read_commands(b"A" * (limit + 1) + b"\n")


def test_a_line_that_has_not_ended_is_accepted_up_to_the_limit_and_refused_beyond_it():
    limit = parser.MAX_LINE_BYTES
    command_parser = CommandParser()

    assert list(command_parser.feed(b"A" * limit)) == []  # may still end in the next feed
    assert list(command_parser.feed(b"\n")) == [[b"A" * limit]]
    with pytest.raises(ProtocolError, match="too big inline request"):
        list(CommandParser().feed(b"A" * (limit + 1)))
