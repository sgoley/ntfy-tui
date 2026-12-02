from ntfy_tui.models import NtfyEvent


def test_event_from_payload_and_urls():
    event = NtfyEvent.from_payload(
        {
            "id": "abc",
            "time": 1764700000,
            "event": "message",
            "topic": "alerts",
            "title": "Disk full",
            "message": "Root filesystem is at 98%",
            "priority": 5,
            "tags": ["warning", "disk"],
            "click": "https://example.com/incident/1",
            "actions": [{"action": "view", "label": "Open", "url": "https://example.com"}],
            "attachment": {"name": "shot.png", "url": "https://example.com/shot.png"},
        },
        server="https://ntfy.example.com",
    )
    assert event.priority_name == "urgent"
    assert event.sequence_key == "abc"
    assert event.headline == "Disk full"
    assert event.action_urls()[0] == "https://example.com/incident/1"
    assert len(event.action_urls()) == 3
    assert '"priority": 5' in event.raw_json()
