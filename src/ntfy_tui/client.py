from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from .models import NtfyEvent


class NtfyError(RuntimeError):
    pass


@dataclass(slots=True)
class HistoryResult:
    events: list[NtfyEvent]
    truncated: bool = False
    status_code: int = 200


def normalize_server(server: str) -> str:
    value = (server or "").strip().rstrip("/")
    if not value:
        raise ValueError("server is required")
    if "://" not in value:
        value = "https://" + value
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"invalid ntfy server URL: {server!r}")
    return value


def rfc2047_header(value: str) -> str:
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        return f"=?UTF-8?B?{encoded}?="


def encode_topic(topic: str) -> str:
    return quote(topic.strip(), safe="")


class NtfyClient:
    def __init__(
        self,
        server: str,
        *,
        token: str | None = None,
        username: str | None = None,
        password: str | None = None,
        ca_bundle: str | None = None,
        user_agent: str = "ntfy-tui/0.1",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.server = normalize_server(server)
        self.token = token or None
        self.username = username or None
        self.password = password or None
        self.ca_bundle = str(Path(ca_bundle).expanduser()) if ca_bundle else None
        self._client = httpx.AsyncClient(
            headers={"User-Agent": user_agent, **self.auth_headers()},
            timeout=httpx.Timeout(30.0, connect=10.0),
            transport=transport,
            verify=self.ca_bundle or True,
        )

    def auth_headers(self) -> dict[str, str]:
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        if self.username is not None and self.password is not None:
            raw = f"{self.username}:{self.password}".encode()
            return {"Authorization": "Basic " + base64.b64encode(raw).decode()}
        return {}

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> NtfyClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    def topic_url(self, topic: str, suffix: str = "") -> str:
        return f"{self.server}/{encode_topic(topic)}{suffix}"

    async def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        detail = response.text.strip()
        try:
            payload = response.json()
            detail = payload.get("error") or payload.get("message") or detail
        except Exception:
            pass
        raise NtfyError(f"HTTP {response.status_code}: {detail or response.reason_phrase}")

    @staticmethod
    def parse_lines(lines: list[str], server: str) -> list[NtfyEvent]:
        events: list[NtfyEvent] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                events.append(NtfyEvent.from_payload(payload, server=server))
        return events

    async def history(
        self,
        topic: str,
        *,
        since: str = "all",
        include_scheduled: bool = True,
        filters: dict[str, str] | None = None,
    ) -> HistoryResult:
        params: dict[str, str] = {"poll": "1", "since": since}
        if include_scheduled:
            params["sched"] = "1"
        if filters:
            params.update({k: v for k, v in filters.items() if v})
        async with self._client.stream(
            "GET", self.topic_url(topic, "/json"), params=params
        ) as response:
            await self._raise_for_status(response)
            lines = [line async for line in response.aiter_lines()]
        events = self.parse_lines(lines, self.server)
        events = [e for e in events if e.event in {"message", "message_clear", "message_delete"}]
        truncated = response.headers.get("X-Messages-Truncated") == "1"
        return HistoryResult(events=events, truncated=truncated, status_code=response.status_code)

    async def stream_events(
        self,
        topic: str,
        *,
        since: str | None = None,
        include_scheduled: bool = False,
    ) -> AsyncIterator[NtfyEvent]:
        params: dict[str, str] = {}
        if since:
            params["since"] = since
        if include_scheduled:
            params["sched"] = "1"
        async with self._client.stream(
            "GET",
            self.topic_url(topic, "/json"),
            params=params,
            timeout=httpx.Timeout(None, connect=10.0),
        ) as response:
            await self._raise_for_status(response)
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict):
                    yield NtfyEvent.from_payload(payload, server=self.server)

    async def publish(
        self,
        topic: str,
        message: str,
        *,
        title: str | None = None,
        priority: int | str | None = None,
        tags: str | list[str] | tuple[str, ...] | None = None,
        click: str | None = None,
        icon: str | None = None,
        attach: str | None = None,
        actions: str | None = None,
        sequence_id: str | None = None,
        cache: bool | None = None,
        firebase: bool | None = None,
        markdown: bool | None = None,
        delay: str | None = None,
        email: str | None = None,
        file_path: str | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if title:
            headers["Title"] = title
        if priority is not None:
            headers["Priority"] = str(priority)
        if tags:
            headers["Tags"] = ",".join(tags) if isinstance(tags, (list, tuple)) else tags
        if click:
            headers["Click"] = click
        if icon:
            headers["Icon"] = icon
        if attach:
            headers["Attach"] = attach
        if actions:
            headers["Actions"] = actions
        if sequence_id:
            headers["X-Sequence-ID"] = sequence_id
        if cache is not None:
            headers["Cache"] = "yes" if cache else "no"
        if firebase is not None:
            headers["Firebase"] = "yes" if firebase else "no"
        if markdown is not None:
            headers["Markdown"] = "yes" if markdown else "no"
        if delay:
            headers["Delay"] = delay
        if email:
            headers["Email"] = email
        if file_path:
            from pathlib import Path

            path = Path(file_path).expanduser()
            headers.setdefault("Filename", path.name)
            if message:
                headers.setdefault("Message", message)
            method = "PUT"
            content = path.read_bytes()
        else:
            method = "POST"
            content = message.encode("utf-8")
        headers = {key: rfc2047_header(value) for key, value in headers.items()}
        response = await self._client.request(
            method, self.topic_url(topic), content=content, headers=headers
        )
        await self._raise_for_status(response)
        try:
            payload = response.json()
        except json.JSONDecodeError:
            payload = {"status": response.status_code, "body": response.text}
        return payload if isinstance(payload, dict) else {"response": payload}

    async def clear(self, topic: str, sequence_id: str) -> dict[str, Any]:
        response = await self._client.put(
            self.topic_url(topic, f"/{quote(sequence_id, safe='')}/clear")
        )
        await self._raise_for_status(response)
        return response.json()

    async def delete(self, topic: str, sequence_id: str) -> dict[str, Any]:
        response = await self._client.delete(
            self.topic_url(topic, f"/{quote(sequence_id, safe='')}")
        )
        await self._raise_for_status(response)
        return response.json()
