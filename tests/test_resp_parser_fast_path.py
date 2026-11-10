"""The quick way of reading arrays (regexes) against the careful way (byte by byte).

test_resp_parser.py runs every case with each way. Here the two are compared with
each other on random input, and the quick way is checked to really be used.
"""

import random

import pytest

from mini_redis import parser
from mini_redis.exceptions import ProtocolError
from mini_redis.parser import CommandParser


def read_commands(data: bytes) -> list[list[bytes]]:
    command_parser = CommandParser()
    return list(command_parser.feed(data))


def no_fast_path(_buffer: bytes, _position: int) -> None:
    return None


def outcome(data: bytes, split_points: list[int]) -> tuple[list[list[bytes]], str | None]:
    """The commands a parser gets out of the data fed in pieces, and the error that stopped it."""
    command_parser = CommandParser()
    commands: list[list[bytes]] = []
    pieces = [data[a:b] for a, b in zip([0, *split_points], [*split_points, len(data)], strict=True)]
    try:
        for piece in pieces:
            commands.extend(command_parser.feed(piece))
    except ProtocolError as error:
        return commands, str(error)
    return commands, None


def random_resp_command(rng: random.Random) -> bytes:
    arguments = [rng.randbytes(rng.choice([0, 1, 2, 5, 40])) for _ in range(rng.choice([1, 1, 2, 3, 4]))]
    if rng.random() < 0.3:
        arguments[0] = rng.choice([b"PING", b"SET", b"a\r\nb"])  # CRLF inside a value is data
    return b"*%d\r\n" % len(arguments) + b"".join(b"$%d\r\n%s\r\n" % (len(a), a) for a in arguments)


def random_input(rng: random.Random) -> bytes:
    parts = []
    for _ in range(rng.randint(1, 6)):
        kind = rng.random()
        if kind < 0.65:
            parts.append(random_resp_command(rng))
        elif kind < 0.8:
            parts.append(rng.choice([b"PING\r\n", b"SET a b\r\n", b"\r\n", b'GET "x y"\r\n']))
        else:
            parts.append(rng.choice([b"*0\r\n", b"*-1\r\n", b"*1\r\n$0\r\n\r\n"]))
    data = b"".join(parts)
    if rng.random() < 0.4:  # damage it: flip, drop or insert a byte somewhere
        position = rng.randrange(len(data))
        action = rng.choice(["flip", "drop", "insert", "cut"])
        if action == "flip":
            data = data[:position] + rng.randbytes(1) + data[position + 1 :]
        elif action == "drop":
            data = data[:position] + data[position + 1 :]
        elif action == "insert":
            data = data[:position] + rng.choice([b"\r\n", b"$", b"*", b"9", b"-"]) + data[position:]
        else:
            data = data[:position]
    return data


@pytest.mark.parametrize("seed", range(400))
def test_the_fast_path_gives_the_same_result_as_the_careful_one_for_any_input_and_split(seed, monkeypatch):
    rng = random.Random(seed)
    data = random_input(rng)
    split_points = sorted(rng.sample(range(len(data) + 1), k=min(len(data) + 1, rng.randint(0, 4))))

    fast = outcome(data, split_points)
    monkeypatch.setattr(parser, "_FAST_ARRAY", no_fast_path)
    careful = outcome(data, split_points)

    assert fast == careful


@pytest.mark.parametrize(
    "data",
    [
        b"*1\r\n$004\r\nPING\r\n",  # leading zeros in a length are accepted, as before
        b"*01\r\n$4\r\nPING\r\n",
        b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n*0\r\n",
        b"*1\r\n$4\r\nPING\r\n*1\r\n$4\r\nPING\r\n",
    ],
)
def test_the_fast_path_handles_what_the_careful_path_accepts(data, monkeypatch):
    fast = read_commands(data)
    monkeypatch.setattr(parser, "_FAST_ARRAY", no_fast_path)

    assert fast == read_commands(data)


def test_the_limits_still_apply_when_the_fast_path_could_have_taken_the_command(monkeypatch):
    monkeypatch.setattr(parser, "MAX_COMMAND_BYTES", 10)

    assert read_commands(b"*2\r\n$5\r\naaaaa\r\n$5\r\nbbbbb\r\n") == [[b"aaaaa", b"bbbbb"]]  # exactly the limit
    with pytest.raises(ProtocolError, match="invalid bulk length"):
        read_commands(b"*2\r\n$6\r\naaaaaa\r\n$5\r\nbbbbb\r\n")
    with pytest.raises(ProtocolError, match="invalid multibulk length"):
        read_commands(b"*%d\r\n" % (parser.MAX_ARGUMENTS + 1))


def test_a_command_cut_in_the_middle_goes_on_correctly_and_the_next_ones_are_fast_again():
    command_parser = CommandParser()

    assert list(command_parser.feed(b"*2\r\n$3\r\nGET\r\n$3\r\nk")) == []
    assert list(command_parser.feed(b"ey\r\n*1\r\n$4\r\nPING\r\n")) == [[b"GET", b"key"], [b"PING"]]


@pytest.fixture
def careful_way_forbidden(monkeypatch):
    def forbidden(self):
        raise AssertionError("the careful way was used")

    monkeypatch.setattr(CommandParser, "_array_length", forbidden)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"*1\r\n$4\r\nPING\r\n", [[b"PING"]]),
        (b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n", [[b"SET", b"k", b"v"]]),
        (b"*2\r\n$3\r\nGET\r\n$0\r\n\r\n", [[b"GET", b""]]),
        (b"*0\r\n", [[]]),
        (b"*1\r\n$4\r\nPING\r\n*1\r\n$4\r\nPING\r\n", [[b"PING"], [b"PING"]]),
    ],
)
def test_a_whole_well_formed_command_is_read_by_the_quick_way(careful_way_forbidden, data, expected):
    assert read_commands(data) == expected


def test_the_quick_way_goes_up_to_exactly_the_argument_limit(careful_way_forbidden, monkeypatch):
    monkeypatch.setattr(parser, "MAX_ARGUMENTS", 3)

    assert read_commands(b"*3\r\n$1\r\na\r\n$1\r\nb\r\n$1\r\nc\r\n") == [[b"a", b"b", b"c"]]


def test_the_quick_way_goes_up_to_exactly_the_size_limit(careful_way_forbidden, monkeypatch):
    monkeypatch.setattr(parser, "MAX_COMMAND_BYTES", 10)

    assert read_commands(b"*2\r\n$5\r\naaaaa\r\n$5\r\nbbbbb\r\n") == [[b"aaaaa", b"bbbbb"]]
