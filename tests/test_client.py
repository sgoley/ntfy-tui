import json
from pathlib import Path

import httpx
import pytest

from ntfy_tui.client import NtfyClient, normalize_server


def test_normalize_server():
    assert normalize_server("ntfy.sh") == "https://ntfy.sh"
    assert normalize_server("https://ntfy.sh/") == "https://ntfy.sh"
    with pytest.raises(ValueError):
        normalize_server("ftp://example.com")


@pytest.mark.asyncio
async def test_history_parses_ndjson_and_truncation():
    seen = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        rows = [
            {"id": "m1", "time": 1, "event": "message", "topic": "alerts", "message": "one"},
            {
                "id": "c1",
                "time": 2,
                "event": "message_clear",
                "topic": "alerts",
                "sequence_id": "m1",
            },
            {"id": "k1", "time": 3, "event": "keepalive", "topic": "alerts"},
        ]
        body = "".join(json.dumps(row) + "\n" for row in rows).encode()
        return httpx.Response(200, content=body, headers={"X-Messages-Truncated": "1"})

    transport = httpx.MockTransport(handler)
    async with NtfyClient("https://ntfy.test", token="tk_test", transport=transport) as client:
        result = await client.history("alerts", since="all")
    assert result.truncated is True
    assert [event.id for event in result.events] == ["m1", "c1"]
    assert "poll=1" in seen["url"]
    assert "since=all" in seen["url"]
    assert "sched=1" in seen["url"]
    assert seen["auth"] == "Bearer tk_test"


@pytest.mark.asyncio
async def test_stream_yields_open_and_message_events():
    async def handler(request: httpx.Request) -> httpx.Response:
        body = (
            b'{"id":"o1","time":1,"event":"open","topic":"alerts"}\n'
            b'{"id":"m1","time":2,"event":"message","topic":"alerts","message":"hi"}\n'
        )
        return httpx.Response(200, content=body)

    async with NtfyClient("https://ntfy.test", transport=httpx.MockTransport(handler)) as client:
        events = [event async for event in client.stream_events("alerts")]
    assert [event.event for event in events] == ["open", "message"]


@pytest.mark.asyncio
async def test_publish_clear_delete_requests():
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.headers, request.content))
        if request.method == "POST":
            return httpx.Response(
                200, json={"id": "m1", "time": 1, "event": "message", "topic": "alerts"}
            )
        return httpx.Response(
            200, json={"id": "x1", "time": 2, "event": "message_clear", "topic": "alerts"}
        )

    async with NtfyClient("https://ntfy.test", transport=httpx.MockTransport(handler)) as client:
        await client.publish(
            "alerts",
            "hello",
            title="Title 😀",
            priority=5,
            tags="a,b",
            click="https://example.com",
            sequence_id="seq",
            cache=False,
        )
        await client.clear("alerts", "seq")
        await client.delete("alerts", "seq")

    method, path, headers, content = calls[0]
    assert method == "POST"
    assert path == "/alerts"
    assert content == b"hello"
    assert headers["Title"].startswith("=?UTF-8?B?")
    assert headers["Priority"] == "5"
    assert headers["Tags"] == "a,b"
    assert headers["X-Sequence-ID"] == "seq"
    assert headers["Cache"] == "no"
    assert calls[1][:2] == ("PUT", "/alerts/seq/clear")
    assert calls[2][:2] == ("DELETE", "/alerts/seq")


@pytest.mark.asyncio
async def test_publish_file_upload_uses_put_and_filename(tmp_path):
    path = tmp_path / "report 😀.bin"
    path.write_bytes(b"abc")
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200, json={"id": "m1", "time": 1, "event": "message", "topic": "alerts"}
        )

    async with NtfyClient("https://ntfy.test", transport=httpx.MockTransport(handler)) as client:
        await client.publish("alerts", "caption 😀", file_path=str(path))

    request = calls[0]
    assert request.method == "PUT"
    assert request.content == b"abc"
    assert request.headers["Filename"].startswith("=?UTF-8?B?")
    assert request.headers["Message"].startswith("=?UTF-8?B?")


@pytest.mark.asyncio
async def test_ca_bundle_is_used_for_tls_verification(tmp_path, monkeypatch):
    import certifi

    ca = tmp_path / "root.crt"
    ca.write_text(Path(certifi.where()).read_text())
    client = NtfyClient("https://ntfy.test", ca_bundle=str(ca))
    assert client.ca_bundle == str(ca)
    await client.close()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    client = NtfyClient("https://ntfy.test", ca_bundle="~/root.crt")
    assert client.ca_bundle == str(ca)
    await client.close()
