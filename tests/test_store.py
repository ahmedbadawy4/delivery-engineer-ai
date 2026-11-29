import pytest

from delivery_engineer_ai.store import State, Store


@pytest.fixture
def store():
    return Store(":memory:")


def test_create_and_find_by_thread(store):
    record = store.create("C1", "100.1", "U1")
    assert record.state is State.INTAKE
    assert store.by_thread("C1", "100.1") == record
    assert store.by_thread("C1", "other") is None


def test_one_record_per_thread(store):
    store.create("C1", "100.1", "U1")
    with pytest.raises(Exception, match="UNIQUE"):
        store.create("C1", "100.1", "U2")


def test_update_and_lookups(store):
    record = store.create("C1", "100.1", "U1")
    updated = store.update(
        record.id,
        state=State.MR_OPEN,
        jira_key="PROJ-7",
        branch="chat/PROJ-7-x",
        mr_iid=12,
        merge_sha="abcdef1234567890",
    )
    assert updated.state is State.MR_OPEN
    assert store.by_mr(12).id == record.id
    assert store.by_branch("chat/PROJ-7-x").id == record.id
    assert store.merged() == []
    store.update(record.id, state=State.MERGED)
    assert [r.id for r in store.merged()] == [record.id]


def test_lookups_do_not_match_empty_values(store):
    store.create("C1", "100.1", "U1")  # branch '', mr 0
    assert store.by_mr(0) is None
    assert store.by_branch("") is None


def test_update_rejects_unknown_columns_and_id(store):
    record = store.create("C1", "100.1", "U1")
    with pytest.raises(ValueError):
        store.update(record.id, nonsense=1)
    with pytest.raises(ValueError):
        store.update(record.id, id=99)


def test_already_seen_is_true_the_second_time(store):
    assert store.already_seen("event-1") is False
    assert store.already_seen("event-1") is True
    assert store.already_seen("event-2") is False


def test_data_survives_a_reopen(tmp_path):
    path = str(tmp_path / "sub" / "state.db")
    first = Store(path)
    record = first.create("C1", "100.1", "U1")
    first.update(record.id, title="Hello", state=State.WORKING)
    first.already_seen("k")
    second = Store(path)
    again = second.by_thread("C1", "100.1")
    assert again.title == "Hello" and again.state is State.WORKING
    assert second.already_seen("k") is True
