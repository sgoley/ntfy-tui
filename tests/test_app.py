import time

import pytest

from ntfy_tui.app import NtfyTuiApp
from ntfy_tui.config import AppConfig
from ntfy_tui.models import NtfyEvent


@pytest.mark.asyncio
async def test_tui_boots_empty(tmp_path):
    cfg = AppConfig(archive_path=tmp_path / "archive.sqlite3", subscriptions=[])
    app = NtfyTuiApp(cfg, config_path=tmp_path / "config.toml")
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.query_one("#events").row_count == 0


@pytest.mark.asyncio
async def test_tui_renders_archived_events(tmp_path):
    archive = tmp_path / "archive.sqlite3"
    cfg = AppConfig(archive_path=archive, subscriptions=[])
    app = NtfyTuiApp(cfg, config_path=tmp_path / "config.toml")
    now = int(time.time())
    app.store.put_event(
        NtfyEvent.from_payload(
            {
                "id": "m1",
                "time": now,
                "event": "message",
                "topic": "alerts",
                "title": "Test alert",
                "message": "hello",
                "priority": 5,
                "tags": ["test"],
            },
            server="https://ntfy.test",
        )
    )
    async with app.run_test(size=(120, 40)) as pilot:
        app.refresh_table()
        await pilot.pause()
        assert app.query_one("#events").row_count == 1
        assert app.current_event() is not None
        assert "Test alert" in str(app.query_one("#detail").content)


@pytest.mark.asyncio
async def test_archive_only_topic_is_in_tree_and_selectable(tmp_path):
    cfg = AppConfig(archive_path=tmp_path / "archive.sqlite3", subscriptions=[])
    app = NtfyTuiApp(cfg, config_path=tmp_path / "config.toml")
    app.store.put_event(
        NtfyEvent.from_payload(
            {"id": "m1", "time": 1, "event": "message", "topic": "old", "message": "x"},
            server="https://ntfy.test",
        )
    )
    async with app.run_test(size=(100, 35)) as pilot:
        await pilot.pause()
        tree = app.query_one("#topics")
        archive_node = tree.root.children[1].children[0]
        assert archive_node.data["type"] == "archive-topic"
        tree.select_node(archive_node)
        await pilot.pause()
        assert app.scoped() == ("https://ntfy.test", "old")


@pytest.mark.asyncio
async def test_help_and_search_keybindings(tmp_path):
    cfg = AppConfig(archive_path=tmp_path / "archive.sqlite3", subscriptions=[])
    app = NtfyTuiApp(cfg, config_path=tmp_path / "config.toml")
    async with app.run_test(size=(100, 35)) as pilot:
        await pilot.press("?")
        await pilot.pause()
        assert type(app.screen).__name__ == "HelpScreen"
        await pilot.press("escape")
        await pilot.pause()
        await pilot.press("/")
        await pilot.pause()
        assert app.focused is not None
        assert app.focused.id == "search"
