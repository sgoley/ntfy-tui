from __future__ import annotations

import httpx

from .client import normalize_server
from .models import NtfyEvent
from .store import ArchiveStore

BATCH_SIZE = 1000
MAX_PAGES = 500


class ArchiveFeedClient:
    """Read-only client for an ntfy-archiver HTTP API."""

    def __init__(
        self,
        url: str,
        *,
        ca_bundle: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = normalize_server(url)
        from pathlib import Path

        verify = str(Path(ca_bundle).expanduser()) if ca_bundle else True
        self._client = httpx.AsyncClient(
            base_url=self.url,
            timeout=httpx.Timeout(30.0, connect=10.0),
            verify=verify,
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> ArchiveFeedClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def fetch_events(self, after_rowid: int, limit: int = BATCH_SIZE) -> dict:
        response = await self._client.get(
            "/v1/events", params={"after_rowid": after_rowid, "limit": limit}
        )
        response.raise_for_status()
        return response.json()

    async def stats(self) -> dict:
        response = await self._client.get("/v1/stats")
        response.raise_for_status()
        return response.json()


async def sync_feed(
    store: ArchiveStore, url: str, server: str, *, ca_bundle: str | None = None
) -> int:
    """Replicate new archive rows from a feed into the local archive.

    Rows arrive already shaped as ntfy API events. The server-side cursor is
    the archive rowid, persisted per feed URL so syncs are incremental and
    resumable. Returns the number of newly stored events.
    """
    cursor_key = f"archive-feed:{url}"
    cursor = int(store.get_state(cursor_key) or 0)
    stored = 0
    async with ArchiveFeedClient(url, ca_bundle=ca_bundle) as client:
        for _ in range(MAX_PAGES):
            page = await client.fetch_events(cursor)
            events = page.get("events") or []
            for payload in events:
                if not isinstance(payload, dict) or not payload.get("id"):
                    continue
                event = NtfyEvent.from_payload(payload, server=server)
                if store.put_event(event):
                    stored += 1
            cursor = int(page.get("last_rowid") or cursor)
            store.set_state(cursor_key, str(cursor))
            if len(events) < BATCH_SIZE:
                break
    return stored
