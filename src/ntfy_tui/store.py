from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable
from pathlib import Path

from .models import NtfyEvent

CONTROL_EVENTS = {"message_clear", "message_delete"}
STORED_EVENTS = {"message", "message_clear", "message_delete"}


class ArchiveStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._migrate()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _migrate(self) -> None:
        with self._lock, self._db:
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    server TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    id TEXT NOT NULL,
                    event TEXT NOT NULL,
                    time INTEGER NOT NULL,
                    expires INTEGER,
                    sequence_id TEXT,
                    title TEXT,
                    message TEXT,
                    priority INTEGER,
                    tags TEXT,
                    click TEXT,
                    raw TEXT NOT NULL,
                    first_seen REAL NOT NULL,
                    PRIMARY KEY (server, topic, id)
                )
                """
            )
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_topic_time ON events(server, topic, time DESC)"
            )
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_sequence ON events(server, topic, sequence_id)"
            )
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

    def put_event(self, event: NtfyEvent) -> bool:
        if event.event not in STORED_EVENTS or not event.id:
            return False
        with self._lock, self._db:
            cur = self._db.execute(
                """
                INSERT OR IGNORE INTO events (
                    server, topic, id, event, time, expires, sequence_id, title, message,
                    priority, tags, click, raw, first_seen
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.server,
                    event.topic,
                    event.id,
                    event.event,
                    event.time,
                    event.expires,
                    event.sequence_id,
                    event.title,
                    event.message,
                    event.priority,
                    json.dumps(list(event.tags), ensure_ascii=False),
                    event.click,
                    json.dumps(event.raw, ensure_ascii=False),
                    time.time(),
                ),
            )
            inserted = cur.rowcount > 0
            if event.event == "message_delete" or (
                inserted
                and event.event == "message"
                and self._delete_exists(event.server, event.topic, event.sequence_key)
            ):
                self.redact_sequence(event.server, event.topic, event.sequence_key)
            return inserted

    def _delete_exists(self, server: str, topic: str, sequence_id: str) -> bool:
        with self._lock:
            row = self._db.execute(
                """
                SELECT 1 FROM events
                WHERE server=? AND topic=? AND event='message_delete' AND sequence_id=?
                LIMIT 1
                """,
                (server, topic, sequence_id),
            ).fetchone()
        return row is not None

    def redact_sequence(self, server: str, topic: str, sequence_id: str) -> int:
        """Honor message_delete by redacting retained content for that sequence.

        The event log remains append-only, but ntfy deletion semantics require a client
        to remove the notification content from its local database.
        """
        with self._lock:
            rows = list(
                self._db.execute(
                    """
                    SELECT rowid AS archive_rowid, raw FROM events
                    WHERE server=? AND topic=? AND event='message'
                      AND (sequence_id=? OR (sequence_id IS NULL AND id=?))
                    """,
                    (server, topic, sequence_id, sequence_id),
                )
            )
            for row in rows:
                try:
                    payload = json.loads(row["raw"])
                except (TypeError, json.JSONDecodeError):
                    continue
                for key in ["title", "click", "icon", "actions", "attachment", "tags"]:
                    payload.pop(key, None)
                payload["message"] = "[redacted after message_delete]"
                payload["redacted"] = True
                payload["redacted_at"] = time.time()
                self._db.execute(
                    """
                    UPDATE events
                    SET title=NULL, message=?, priority=NULL, tags=NULL, click=NULL, raw=?
                    WHERE rowid=?
                    """,
                    (
                        payload["message"],
                        json.dumps(payload, ensure_ascii=False),
                        row["archive_rowid"],
                    ),
                )
            if rows:
                self._db.commit()
            return len(rows)

    def get_state(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM sync_state WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_state(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO sync_state(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def put_events(self, events: Iterable[NtfyEvent]) -> int:
        return sum(1 for event in events if self.put_event(event))

    def _rows(
        self,
        *,
        server: str | None = None,
        topic: str | None = None,
        limit: int | None = None,
    ) -> list[sqlite3.Row]:
        where: list[str] = []
        args: list[object] = []
        if server:
            where.append("server = ?")
            args.append(server)
        if topic:
            where.append("topic = ?")
            args.append(topic)
        sql = "SELECT rowid AS archive_rowid, server, topic, raw FROM events"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY time ASC, rowid ASC"
        if limit is not None:
            # State needs the full sequence, so this limit is applied after annotation.
            pass
        with self._lock:
            return list(self._db.execute(sql, args))

    @staticmethod
    def annotate(events: list[NtfyEvent]) -> list[NtfyEvent]:
        final_state: dict[tuple[str, str, str], str] = {}
        latest_message: dict[tuple[str, str, str], str] = {}
        for event in sorted(events, key=lambda e: (e.time, e.archive_rowid)):
            key = (event.server, event.topic, event.sequence_key)
            if event.event == "message":
                final_state[key] = "active"
                latest_message[key] = event.id
            elif event.event == "message_clear":
                final_state[key] = "cleared"
            elif event.event == "message_delete":
                final_state[key] = "deleted"
        for event in events:
            key = (event.server, event.topic, event.sequence_key)
            state = final_state.get(key, "active" if event.event == "message" else "unknown")
            if event.event == "message" and latest_message.get(key) != event.id:
                event.archive_state = "superseded"
            elif event.event == "message":
                event.archive_state = state
            else:
                event.archive_state = state if state in {"cleared", "deleted"} else event.event
        return events

    def list_events(
        self,
        *,
        server: str | None = None,
        topic: str | None = None,
        query: str = "",
        state: str = "all",
        event_type: str = "all",
        limit: int = 1000,
    ) -> list[NtfyEvent]:
        events: list[NtfyEvent] = []
        for row in self._rows(server=server, topic=topic):
            try:
                payload = json.loads(row["raw"])
            except (TypeError, json.JSONDecodeError):
                continue
            event = NtfyEvent.from_payload(payload, server=str(row["server"]))
            event.topic = str(row["topic"])
            event.archive_rowid = int(row["archive_rowid"])
            events.append(event)
        events = self.annotate(events)
        needle = query.strip().lower()
        if needle:
            events = [e for e in events if self._matches(e, needle)]
        if state != "all":
            events = [e for e in events if e.archive_state == state]
        if event_type != "all":
            events = [e for e in events if e.event == event_type]
        return sorted(events, key=lambda e: (e.time, e.archive_rowid), reverse=True)[:limit]

    @staticmethod
    def _matches(event: NtfyEvent, needle: str) -> bool:
        haystack = "\n".join(
            [
                event.id,
                event.sequence_id or "",
                event.title or "",
                event.message or "",
                " ".join(event.tags),
                event.topic,
                event.event,
            ]
        ).lower()
        return needle in haystack

    def topics(self) -> list[dict[str, object]]:
        with self._lock:
            rows = list(
                self._db.execute(
                    """
                    SELECT server, topic, COUNT(*) AS events, MAX(time) AS last_time
                    FROM events GROUP BY server, topic ORDER BY last_time DESC
                    """
                )
            )
        return [dict(row) for row in rows]

    def counts(self, *, server: str | None = None, topic: str | None = None) -> dict[str, int]:
        events = self.list_events(server=server, topic=topic, limit=1_000_000)
        counts = {
            "events": len(events),
            "messages": 0,
            "active": 0,
            "cleared": 0,
            "deleted": 0,
            "superseded": 0,
        }
        counted_sequences: set[tuple[str, str, str]] = set()
        for event in events:
            if event.event == "message":
                counts["messages"] += 1
            state = event.archive_state or "unknown"
            key = (event.server, event.topic, event.sequence_key)
            if state in {"active", "cleared", "deleted"} and key not in counted_sequences:
                counts[state] += 1
                counted_sequences.add(key)
            if state == "superseded":
                counts["superseded"] += 1
        return counts

    def get_event(self, server: str, topic: str, event_id: str) -> NtfyEvent | None:
        with self._lock:
            row = self._db.execute(
                "SELECT rowid AS archive_rowid, raw FROM events WHERE server=? AND topic=? AND id=?",
                (server, topic, event_id),
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["raw"])
        event = NtfyEvent.from_payload(payload, server=server)
        event.archive_rowid = int(row["archive_rowid"])
        return event
