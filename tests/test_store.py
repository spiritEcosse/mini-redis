from mini_redis.store import Store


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
