import pytest

from mini_redis.exceptions import WrongTypeError
from mini_redis.store import Store, Ttl

LARGEST = 2**63 - 1  # the biggest position a client can send
MAX_STEPS = 1000  # plenty for the small stores in these tests


def test_a_missing_key_reads_as_none():
    assert Store().get(b"nope") is None


def test_a_value_set_can_be_read_back():
    store = Store()

    store.set(b"k", b"v")

    assert store.get(b"k") == b"v"


def test_setting_a_key_again_replaces_its_value():
    store = Store()
    store.set(b"k", b"old")

    store.set(b"k", b"new")

    assert store.get(b"k") == b"new"


def test_an_empty_value_is_stored_and_is_not_missing():
    store = Store()

    store.set(b"k", b"")

    assert store.get(b"k") == b""


def test_keys_are_binary_safe_and_case_sensitive():
    store = Store()
    store.set(b"a\r\n\x00", b"1")
    store.set(b"K", b"upper")

    assert store.get(b"a\r\n\x00") == b"1"
    assert store.get(b"k") is None


def test_stores_are_independent():
    first, second = Store(), Store()

    first.set(b"k", b"v")

    assert second.get(b"k") is None


def test_a_key_with_an_expiry_is_readable_until_it_runs_out(store, clock):
    store.set(b"k", b"v", expire_in=10)

    clock.advance(9)
    assert store.get(b"k") == b"v"

    clock.advance(2)  # 11 seconds in
    assert store.get(b"k") is None


def test_a_key_is_still_there_at_the_exact_deadline(store, clock):
    store.set(b"k", b"v", expire_in=10)

    clock.advance(10)
    assert store.get(b"k") == b"v"  # like Redis: expired means strictly past the deadline

    clock.advance(0.001)
    assert store.get(b"k") is None


def test_setting_without_an_expiry_clears_the_old_one(store, clock):
    store.set(b"k", b"old", expire_in=10)

    store.set(b"k", b"new")

    clock.advance(1000)
    assert store.get(b"k") == b"new"


def test_setting_with_a_new_expiry_replaces_the_old_one(store, clock):
    store.set(b"k", b"v", expire_in=10)
    store.set(b"k", b"v", expire_in=100)

    clock.advance(50)
    assert store.get(b"k") == b"v"


def test_a_key_that_expired_can_be_set_again_without_inheriting_the_old_expiry(store, clock):
    store.set(b"k", b"v", expire_in=1)
    clock.advance(2)
    assert store.get(b"k") is None  # the read notices the expiry

    store.set(b"k", b"fresh")

    clock.advance(1000)
    assert store.get(b"k") == b"fresh"


def test_expiry_of_one_key_does_not_touch_another(store, clock):
    store.set(b"short", b"1", expire_in=1)
    store.set(b"long", b"2")

    clock.advance(5)

    assert store.get(b"short") is None
    assert store.get(b"long") == b"2"


def test_the_default_clock_is_a_real_one():
    store = Store()

    store.set(b"k", b"v", expire_in=60)

    assert store.get(b"k") == b"v"


def test_deleting_a_key_removes_it_and_says_so(store):
    store.set(b"k", b"v")

    assert store.delete(b"k") is True
    assert store.get(b"k") is None


def test_deleting_a_missing_key_says_so(store):
    assert store.delete(b"nope") is False


def test_deleting_twice_only_succeeds_the_first_time(store):
    store.set(b"k", b"v")

    assert [store.delete(b"k"), store.delete(b"k")] == [True, False]


def test_deleting_leaves_other_keys_alone(store):
    store.set(b"a", b"1")
    store.set(b"b", b"2")

    store.delete(b"a")

    assert store.get(b"b") == b"2"


def test_an_expired_key_counts_as_already_gone(store, clock):
    store.set(b"k", b"v", expire_in=1)
    clock.advance(2)

    assert store.delete(b"k") is False


def test_deleting_also_forgets_the_expiry(store, clock):
    store.set(b"k", b"old", expire_in=10)
    store.delete(b"k")

    store.set(b"k", b"new")  # a fresh key must not inherit the old deadline

    clock.advance(1000)
    assert store.get(b"k") == b"new"


def test_reading_a_deleted_key_after_its_old_deadline_is_just_a_miss(store, clock):
    store.set(b"k", b"v", expire_in=10)
    store.delete(b"k")

    clock.advance(20)  # past the deadline the deleted key used to have

    assert store.get(b"k") is None
    assert store.delete(b"k") is False


def test_update_creates_a_missing_key_that_never_expires(store, clock):
    store.update(b"k", b"1")

    clock.advance(1000)
    assert store.get(b"k") == b"1"


def test_update_replaces_the_value_and_keeps_the_expiry(store, clock):
    store.set(b"k", b"old", expire_in=10)

    store.update(b"k", b"new")

    clock.advance(9)
    assert store.get(b"k") == b"new"
    clock.advance(2)
    assert store.get(b"k") is None  # the deadline set before the update still applies


def test_update_of_an_expired_key_starts_fresh_without_the_old_deadline(store, clock):
    store.set(b"k", b"old", expire_in=1)
    clock.advance(2)

    store.update(b"k", b"new")

    clock.advance(1000)
    assert store.get(b"k") == b"new"


def test_expire_gives_an_existing_key_a_deadline(store, clock):
    store.set(b"k", b"v")

    assert store.expire(b"k", 10) is True

    clock.advance(9)
    assert store.get(b"k") == b"v"
    clock.advance(2)
    assert store.get(b"k") is None


@pytest.mark.parametrize(("first", "second", "still_there_at"), [(10, 100, 50), (100, 10, 5)])
def test_expire_replaces_the_old_deadline_whether_longer_or_shorter(
    store, clock, first, second, still_there_at
):
    store.set(b"k", b"v", expire_in=first)

    store.expire(b"k", second)

    clock.advance(still_there_at)
    assert store.get(b"k") == b"v"
    clock.advance(second)  # now well past the new deadline
    assert store.get(b"k") is None


def test_expire_of_a_missing_key_does_nothing_and_says_so(store):
    assert store.expire(b"nope", 10) is False
    assert store.get(b"nope") is None


def test_expire_of_an_expired_key_says_it_is_gone(store, clock):
    store.set(b"k", b"v", expire_in=1)
    clock.advance(2)

    assert store.expire(b"k", 100) is False
    assert store.get(b"k") is None


@pytest.mark.parametrize("expire_in", [0, -1, -1000])
def test_a_deadline_that_is_not_in_the_future_removes_the_key(store, expire_in):
    store.set(b"k", b"v")

    assert store.expire(b"k", expire_in) is True
    assert store.get(b"k") is None
    assert store.expire(b"k", expire_in) is False  # nothing left to remove


def test_expire_keeps_the_value(store):
    store.set(b"k", b"hello")

    store.expire(b"k", 10)

    assert store.get(b"k") == b"hello"


def test_time_to_live_of_a_missing_key(store):
    assert store.time_to_live(b"nope") is Ttl.MISSING


def test_time_to_live_of_a_key_without_expiry(store):
    store.set(b"k", b"v")

    assert store.time_to_live(b"k") is Ttl.PERSISTENT


def test_time_to_live_counts_down_the_seconds_left(store, clock):
    store.set(b"k", b"v", expire_in=10)
    assert store.time_to_live(b"k") == 10

    clock.advance(2.5)
    assert store.time_to_live(b"k") == 7.5


def test_time_to_live_of_an_expired_key_is_missing(store, clock):
    store.set(b"k", b"v", expire_in=1)
    clock.advance(2)

    assert store.time_to_live(b"k") is Ttl.MISSING


def test_a_plain_set_makes_the_key_persistent_again(store):
    store.set(b"k", b"v", expire_in=10)

    store.set(b"k", b"w")

    assert store.time_to_live(b"k") is Ttl.PERSISTENT


def test_update_does_not_change_the_time_left(store, clock):
    store.set(b"k", b"v", expire_in=10)
    clock.advance(4)

    store.update(b"k", b"w")

    assert store.time_to_live(b"k") == 6


def test_a_deadline_one_second_away_keeps_the_key_for_that_second(store, clock):
    store.set(b"k", b"v")

    assert store.expire(b"k", 1) is True  # one second is a deadline, not "now"

    clock.advance(0.5)
    assert store.get(b"k") == b"v"
    clock.advance(1)
    assert store.get(b"k") is None


def test_len_counts_the_keys_held(store):
    assert len(store) == 0

    store.set(b"a", b"1")
    store.set(b"b", b"2")
    store.set(b"a", b"3")  # replacing a key does not add one

    assert len(store) == 2


def test_remove_expired_drops_keys_past_their_deadline_without_anyone_reading_them(store, clock):
    store.set(b"short", b"1", expire_in=1)
    store.set(b"long", b"2", expire_in=100)
    store.set(b"forever", b"3")
    clock.advance(2)

    store.remove_expired(MAX_STEPS)

    assert len(store) == 2  # "short" is gone from memory, not just hidden
    assert store.get(b"long") == b"2"
    assert store.get(b"forever") == b"3"


def test_remove_expired_leaves_a_key_at_its_exact_deadline(store, clock):
    store.set(b"k", b"v", expire_in=10)

    clock.advance(10)
    store.remove_expired(MAX_STEPS)
    assert len(store) == 1  # like Redis: expired means strictly past the deadline

    clock.advance(0.001)
    store.remove_expired(MAX_STEPS)
    assert len(store) == 0


def test_a_key_set_again_without_expiry_survives_its_old_deadline(store, clock):
    store.set(b"k", b"v", expire_in=1)
    store.set(b"k", b"w")
    clock.advance(2)

    store.remove_expired(MAX_STEPS)

    assert store.get(b"k") == b"w"


def test_a_key_given_a_later_deadline_survives_the_old_one(store, clock):
    store.set(b"k", b"v", expire_in=1)
    store.expire(b"k", 100)
    clock.advance(2)

    store.remove_expired(MAX_STEPS)
    assert len(store) == 1

    clock.advance(200)
    store.remove_expired(MAX_STEPS)
    assert len(store) == 0


def test_a_key_given_a_sooner_deadline_is_removed_at_the_new_one(store, clock):
    store.set(b"k", b"v", expire_in=100)
    store.expire(b"k", 1)
    clock.advance(2)

    store.remove_expired(MAX_STEPS)

    assert len(store) == 0


def test_a_deleted_and_recreated_key_is_not_removed_by_the_old_deadline(store, clock):
    store.set(b"k", b"v", expire_in=1)
    store.delete(b"k")
    store.set(b"k", b"new")
    clock.advance(2)

    store.remove_expired(MAX_STEPS)

    assert store.get(b"k") == b"new"


def test_update_keeps_the_deadline_so_the_sweep_still_removes_the_key(store, clock):
    store.set(b"n", b"1", expire_in=1)
    store.update(b"n", b"2")
    clock.advance(2)

    store.remove_expired(MAX_STEPS)

    assert len(store) == 0


def test_remove_expired_ignores_deadlines_still_in_the_future(store, clock):
    store.set(b"k", b"v", expire_in=10)
    clock.advance(5)

    assert store.remove_expired(MAX_STEPS) == 0
    assert len(store) == 1


def test_remove_expired_stops_at_the_step_limit_and_reports_the_work_done(store, clock):
    for number in range(5):
        store.set(b"k%d" % number, b"v", expire_in=1)
    clock.advance(2)

    steps = [store.remove_expired(max_steps=2) for _ in range(4)]

    assert steps == [2, 2, 1, 0]  # a result below the limit means nothing more was due
    assert len(store) == 0


def test_a_deadline_reset_again_and_again_does_not_grow_the_schedule_forever(store, clock):
    for number in range(5000):
        store.set(b"k", b"v", expire_in=1000 + number)

    assert len(store._deadlines) < 1100  # pokes at a private list on purpose: the bound is the point

    clock.advance(6000)  # past the last deadline, 1000 + 4999
    store.remove_expired(MAX_STEPS)
    assert len(store) == 0  # compacting the schedule lost nothing


def test_rebuilding_the_schedule_keeps_the_deadlines_of_other_keys(store, clock):
    store.set(b"victim", b"v", expire_in=10)
    store.set(b"persistent", b"p")
    for number in range(5000):  # enough resets to compact the schedule several times
        store.set(b"churn", b"v", expire_in=100_000 + number)

    clock.advance(11)
    store.remove_expired(MAX_STEPS)

    assert store.get(b"victim") is None
    assert len(store) == 2  # churn and persistent are still there


def test_the_schedule_is_rebuilt_exactly_when_it_outgrows_its_limit(store):
    store.set(b"a", b"v", expire_in=1000)
    store.set(b"b", b"v", expire_in=1000)
    limit = 2 * len(store) + Store._SCHEDULE_SLACK  # pokes at privates on purpose: the limit is the point

    for number in range(limit - 2):  # one stale pair more with every reset of "a"
        store.set(b"a", b"v", expire_in=1001 + number)
    assert len(store._deadlines) == limit  # at the limit: not rebuilt yet

    store.set(b"a", b"v", expire_in=5000)
    assert len(store._deadlines) == 2  # past it: only the live pair of each key is kept


def test_push_left_makes_a_list_with_the_last_value_first(store):
    assert store.push_left(b"k", (b"a", b"b", b"c")) == 3

    assert store.get_list(b"k") == (b"c", b"b", b"a")


def test_push_left_onto_a_list_adds_in_front_and_counts_the_whole_list(store):
    store.push_left(b"k", (b"a",))

    assert store.push_left(b"k", (b"b", b"c")) == 3

    assert store.get_list(b"k") == (b"c", b"b", b"a")


def test_push_left_keeps_the_expiry_of_the_list(store, clock):
    store.push_left(b"k", (b"a",))
    store.expire(b"k", 100)
    clock.advance(40)

    store.push_left(b"k", (b"b",))

    assert store.time_to_live(b"k") == 60


def test_push_left_onto_an_expired_list_starts_a_fresh_one(store, clock):
    store.push_left(b"k", (b"old",))
    store.expire(b"k", 10)
    clock.advance(11)

    assert store.push_left(b"k", (b"new",)) == 1

    assert store.get_list(b"k") == (b"new",)
    assert store.time_to_live(b"k") is Ttl.PERSISTENT


def test_get_list_of_a_missing_key_is_empty(store):
    assert store.get_list(b"nope") == ()


def test_a_string_is_not_a_list_and_a_list_is_not_a_string(store):
    store.set(b"text", b"v")
    store.push_left(b"items", (b"a",))

    with pytest.raises(WrongTypeError):
        store.push_left(b"text", (b"x",))
    with pytest.raises(WrongTypeError):
        store.get_list(b"text")
    with pytest.raises(WrongTypeError):
        store.get(b"items")
    with pytest.raises(WrongTypeError):
        store.update(b"items", b"1")

    assert store.get(b"text") == b"v"  # the failed calls changed nothing
    assert store.get_list(b"items") == (b"a",)


def test_set_replaces_a_list_with_a_string(store):
    store.push_left(b"k", (b"a",))

    store.set(b"k", b"v")

    assert store.get(b"k") == b"v"


def test_a_list_can_be_given_a_deadline_checked_and_deleted(store):
    store.push_left(b"k", (b"a",))

    assert store.expire(b"k", 30) is True
    assert store.time_to_live(b"k") == 30
    assert store.delete(b"k") is True
    assert store.get_list(b"k") == ()


def test_the_sweep_removes_an_expired_list_like_any_key(store, clock):
    store.push_left(b"k", (b"a",))
    store.expire(b"k", 1)
    clock.advance(2)

    store.remove_expired(MAX_STEPS)

    assert len(store) == 0


@pytest.fixture
def letters(store):
    store.push_left(b"k", (b"e", b"d", b"c", b"b", b"a"))  # the list is a b c d e
    return store


@pytest.mark.parametrize(
    ("start", "stop", "expected"),
    [
        (0, -1, (b"a", b"b", b"c", b"d", b"e")),
        (0, 0, (b"a",)),
        (1, 2, (b"b", b"c")),
        (4, 4, (b"e",)),
        (-2, -1, (b"d", b"e")),
        (-1, -1, (b"e",)),
        (-100, 100, (b"a", b"b", b"c", b"d", b"e")),  # out-of-range positions are clamped
        (0, LARGEST, (b"a", b"b", b"c", b"d", b"e")),
        (-LARGEST - 1, -1, (b"a", b"b", b"c", b"d", b"e")),
        (3, 1, ()),  # start after stop
        (5, 10, ()),  # start past the end
        (-100, -50, ()),  # stop before the start of the list
        (0, -6, ()),
        (-6, -6, ()),
    ],
)
def test_list_range_follows_the_redis_rules_for_positions(letters, start, stop, expected):
    assert letters.list_range(b"k", start, stop) == expected


def test_list_range_of_a_missing_key_is_empty(store):
    assert store.list_range(b"nope", 0, -1) == ()


def test_list_range_of_a_string_is_a_wrongtype_error(store):
    store.set(b"k", b"v")

    with pytest.raises(WrongTypeError):
        store.list_range(b"k", 0, -1)
