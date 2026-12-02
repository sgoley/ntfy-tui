from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

PRIORITY_NAMES = {1: "min", 2: "low", 3: "default", 4: "high", 5: "urgent"}
PRIORITY_MARKS = {1: "▁", 2: "▂", 3: "▄", 4: "▆", 5: "█"}
STATE_MARKS = {
    "active": "●",
    "cleared": "◌",
    "deleted": "✕",
    "superseded": "◆",
    "unknown": "?",
}


def utc_local_time(timestamp: int | float | None) -> str:
    if not timestamp:
        return "—"
    return datetime.fromtimestamp(timestamp, tz=UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def short_time(timestamp: int | float | None) -> str:
    if not timestamp:
        return "—"
    dt = datetime.fromtimestamp(timestamp, tz=UTC).astimezone()
    today = datetime.now().astimezone().date()
    return dt.strftime("%H:%M:%S") if dt.date() == today else dt.strftime("%m-%d %H:%M")


def compact_text(value: str | None, length: int = 96) -> str:
    text = " ".join((value or "").split())
    if len(text) <= length:
        return text
    return text[: max(0, length - 1)] + "…"


@dataclass(slots=True)
class NtfyEvent:
    id: str
    time: int
    event: str
    topic: str
    server: str = ""
    expires: int | None = None
    sequence_id: str | None = None
    title: str | None = None
    message: str | None = None
    priority: int = 3
    tags: tuple[str, ...] = ()
    click: str | None = None
    icon: str | None = None
    actions: list[dict[str, Any]] = field(default_factory=list)
    attachment: dict[str, Any] | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    archive_state: str | None = None
    archive_rowid: int = 0

    @classmethod
    def from_payload(cls, payload: dict[str, Any], server: str = "") -> NtfyEvent:
        tags = payload.get("tags") or ()
        if isinstance(tags, str):
            tags = tuple(part.strip() for part in tags.split(",") if part.strip())
        actions = payload.get("actions") or []
        if not isinstance(actions, list):
            actions = []
        attachment = payload.get("attachment")
        if not isinstance(attachment, dict):
            attachment = None
        return cls(
            id=str(payload.get("id", "")),
            time=int(payload.get("time", 0) or 0),
            event=str(payload.get("event", "message")),
            topic=str(payload.get("topic", "")),
            server=server,
            expires=(int(payload["expires"]) if payload.get("expires") is not None else None),
            sequence_id=payload.get("sequence_id"),
            title=payload.get("title"),
            message=payload.get("message"),
            priority=int(payload.get("priority", 3) or 3),
            tags=tuple(tags),
            click=payload.get("click"),
            icon=payload.get("icon"),
            actions=actions,
            attachment=attachment,
            raw=dict(payload),
        )

    @property
    def sequence_key(self) -> str:
        return self.sequence_id or self.id

    @property
    def priority_name(self) -> str:
        return PRIORITY_NAMES.get(self.priority, str(self.priority))

    @property
    def priority_mark(self) -> str:
        return PRIORITY_MARKS.get(self.priority, "·")

    @property
    def state_mark(self) -> str:
        return STATE_MARKS.get(self.archive_state or "unknown", "?")

    @property
    def headline(self) -> str:
        if self.title:
            return compact_text(self.title, 64)
        if self.message:
            return compact_text(self.message, 64)
        if self.event == "message_clear":
            return f"cleared {self.sequence_key}"
        if self.event == "message_delete":
            return f"deleted {self.sequence_key}"
        return self.event

    @property
    def body_preview(self) -> str:
        return compact_text(self.message, 140)

    @property
    def is_message(self) -> bool:
        return self.event == "message"

    @property
    def is_control(self) -> bool:
        return self.event in {"message_clear", "message_delete"}

    def raw_json(self) -> str:
        return json.dumps(self.raw, indent=2, sort_keys=True, ensure_ascii=False)

    def action_urls(self) -> list[str]:
        urls: list[str] = []
        if self.click:
            urls.append(self.click)
        if self.attachment and self.attachment.get("url"):
            urls.append(str(self.attachment["url"]))
        for action in self.actions:
            url = action.get("url") if isinstance(action, dict) else None
            if url:
                urls.append(str(url))
        return urls
