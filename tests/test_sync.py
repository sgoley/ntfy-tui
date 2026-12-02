import time

import pytest

from ntfy_tui.store import ArchiveStore
from ntfy_tui.sync import sync_feed


def make_transport(pages):
    import httpx

    async def handler(request: httpx.Request) -> httpx.Response:
        after = int(request.url.params.get("after_rowid", "0"))
        rows = [row for row in pages if row["archive_rowid"] > after]
        limit = int(request.url.params.get("limit", "1000"))
        batch = rows[:limit]
        last = batch[-1]["archive_rowid"] if batch else after
        return httpx.Response(200, json={"events": batch, "last_rowid": last, "total": len(pages)})

    return httpx.MockTransport(handler)


def row(rowid, mid, topic="alerts", message="hi", sequence=None):
    payload = {
        "id": mid,
        "time": int(time.time()) - (100 - rowid),
        "event": "message",
        "topic": topic,
        "message": message,
        "priority": 3,
        "archive_rowid": rowid,
    }
    if sequence:
        payload["sequence_id"] = sequence
    return payload


@pytest.mark.asyncio
async def test_sync_feed_replicates_and_resumes(tmp_path, monkeypatch):

    from ntfy_tui import sync as sync_mod

    rows = [row(1, "m1"), row(2, "m2"), row(3, "m3", topic="other")]
    transport = make_transport(rows)

    real_client = sync_mod.ArchiveFeedClient

    class FakeClient:
        def __init__(self, url, *, ca_bundle=None):
            self._real = real_client(url, ca_bundle=ca_bundle, transport=transport)

        async def __aenter__(self):
            return self._real

        async def __aexit__(self, *args):
            await self._real.close()

    monkeypatch.setattr(sync_mod, "ArchiveFeedClient", FakeClient)

    store = ArchiveStore(tmp_path / "archive.sqlite3")
    count = await sync_feed(store, "https://archive.test", "https://ntfy.test")
    assert count == 3
    assert store.get_state("archive-feed:https://archive.test") == "3"

    events = store.list_events(server="https://ntfy.test")
    assert {e.topic for e in events} == {"alerts", "other"}

    # second run: nothing new, cursor unchanged
    count = await sync_feed(store, "https://archive.test", "https://ntfy.test")
    assert count == 0


@pytest.mark.asyncio
async def test_sync_feed_dedupes_live_observed_events(tmp_path, monkeypatch):
    from ntfy_tui import sync as sync_mod
    from ntfy_tui.models import NtfyEvent

    rows = [row(1, "m1")]
    transport = make_transport(rows)

    real_client = sync_mod.ArchiveFeedClient

    class FakeClient:
        def __init__(self, url, *, ca_bundle=None):
            self._real = real_client(url, ca_bundle=ca_bundle, transport=transport)

        async def __aenter__(self):
            return self._real

        async def __aexit__(self, *args):
            await self._real.close()

    monkeypatch.setattr(sync_mod, "ArchiveFeedClient", FakeClient)

    store = ArchiveStore(tmp_path / "archive.sqlite3")
    live = NtfyEvent.from_payload(row(0, "m1"), server="https://ntfy.test")
    assert store.put_event(live) is True

    count = await sync_feed(store, "https://archive.test", "https://ntfy.test")
    assert count == 0  # already present; not double-counted
    assert len(store.list_events(server="https://ntfy.test")) == 1
