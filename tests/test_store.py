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
