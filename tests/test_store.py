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
