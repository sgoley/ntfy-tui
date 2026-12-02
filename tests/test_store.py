import time

from ntfy_tui.models import NtfyEvent
from ntfy_tui.store import ArchiveStore


def payload(event_id, event_type, seq, ts, message="body"):
    return {
        "id": event_id,
        "time": ts,
        "event": event_type,
        "topic": "alerts",
        "sequence_id": seq,
        "message": message if event_type == "message" else None,
    }


def test_archive_preserves_cleared_and_deleted_lifecycle(tmp_path):
    store = ArchiveStore(tmp_path / "archive.sqlite3")
    now = int(time.time())
    events = [
        NtfyEvent.from_payload(payload("m1", "message", "seq1", now - 100), "https://ntfy.test"),
        NtfyEvent.from_payload(
            payload("c1", "message_clear", "seq1", now - 90), "https://ntfy.test"
        ),
        NtfyEvent.from_payload(payload("m2", "message", "seq2", now - 80), "https://ntfy.test"),
        NtfyEvent.from_payload(
            payload("d2", "message_delete", "seq2", now - 70), "https://ntfy.test"
        ),
    ]
    assert store.put_events(events) == 4
    rows = store.list_events(server="https://ntfy.test", topic="alerts")
    by_id = {event.id: event for event in rows}
    assert by_id["m1"].archive_state == "cleared"
    assert by_id["c1"].archive_state == "cleared"
    assert by_id["m2"].archive_state == "deleted"
    assert by_id["m2"].message == "[redacted after message_delete]"
    assert by_id["d2"].archive_state == "deleted"
    assert len(store.list_events(state="cleared")) == 2
    assert len(store.list_events(state="deleted")) == 2
    assert len(store.list_events(event_type="message")) == 2


def test_update_same_sequence_is_superseded(tmp_path):
    store = ArchiveStore(tmp_path / "archive.sqlite3")
    now = int(time.time())
    first = NtfyEvent.from_payload(payload("m1", "message", "seq", now - 10, "50%"), "s")
    second = NtfyEvent.from_payload(payload("m2", "message", "seq", now, "done"), "s")
    store.put_events([first, second])
    rows = {event.id: event for event in store.list_events(server="s", topic="alerts")}
    assert rows["m1"].archive_state == "superseded"
    assert rows["m2"].archive_state == "active"
    assert len(store.list_events(query="done")) == 1


def test_delete_tombstone_redacts_message_that_arrives_later(tmp_path):
    store = ArchiveStore(tmp_path / "archive.sqlite3")
    now = int(time.time())
    delete = NtfyEvent.from_payload(payload("d1", "message_delete", "seq", now, ""), "s")
    message = NtfyEvent.from_payload(payload("m1", "message", "seq", now - 10, "secret"), "s")
    store.put_event(delete)
    store.put_event(message)
    rows = {event.id: event for event in store.list_events(server="s", topic="alerts")}
    assert rows["m1"].message == "[redacted after message_delete]"
