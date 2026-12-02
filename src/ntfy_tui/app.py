from __future__ import annotations

import asyncio
import contextlib
import json
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from rich.markup import escape
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Select,
    Sparkline,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
    Tree,
)

from .client import NtfyClient
from .config import AppConfig, Subscription, default_config_path
from .models import NtfyEvent, compact_text, utc_local_time
from .notify import NativeNotifier
from .store import STORED_EVENTS, ArchiveStore
from .sync import sync_feed

STATE_COLORS = {
    "active": "#7ef29d",
    "cleared": "#f5c97b",
    "deleted": "#ff6b7a",
    "superseded": "#8aa4ff",
    "unknown": "#8992a6",
    "message_clear": "#f5c97b",
    "message_delete": "#ff6b7a",
}
PRIORITY_COLORS = {1: "#748098", 2: "#79aaff", 3: "#b8c5dd", 4: "#f5c97b", 5: "#ff6b7a"}


@dataclass
class TopicRuntime:
    subscription: Subscription
    client: NtfyClient
    status: str = "idle"
    last_event_id: str | None = None
    last_error: str | None = None
    worker: Any | None = None
    paused: bool = False

    @property
    def key(self) -> str:
        return self.subscription.key


class AddSubscriptionScreen(ModalScreen[Subscription | None]):
    BINDINGS: ClassVar[list[tuple[str, str, str]]] = [("escape", "cancel", "Cancel")]

    def __init__(self, default_server: str) -> None:
        super().__init__()
        self.default_server = default_server

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("Subscribe to a topic", id="dialog-title")
            yield Input(value=self.default_server, placeholder="https://ntfy.sh", id="server")
            yield Input(placeholder="topic name", id="topic")
            yield Input(placeholder="access token (optional)", password=True, id="token")
            yield Input(placeholder="username (optional)", id="username")
            yield Input(placeholder="password (optional)", password=True, id="password")
            yield Static(
                "Credentials are saved in plain text in the local config if you add the topic.",
                id="dialog-note",
            )
            with Horizontal(id="dialog-buttons"):
                yield Button("Subscribe", variant="primary", id="subscribe")
                yield Button("Cancel", id="cancel")

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(None)
            return
        try:
            sub = Subscription(
                server=self.query_one("#server", Input).value.strip(),
                topic=self.query_one("#topic", Input).value.strip(),
                token=self.query_one("#token", Input).value.strip() or None,
                username=self.query_one("#username", Input).value.strip() or None,
                password=self.query_one("#password", Input).value.strip() or None,
            )
        except ValueError as exc:
            self.query_one("#dialog-note", Static).update(f"[bold #ff6b7a]{escape(str(exc))}[/]")
            return
        self.dismiss(sub)


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS: ClassVar[list[tuple[str, str, str]]] = [
        ("escape", "cancel", "Cancel"),
        ("n", "cancel", "No"),
        ("y", "confirm", "Yes"),
    ]

    def __init__(self, prompt: str) -> None:
        super().__init__()
        self.prompt = prompt

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("Confirm", id="dialog-title")
            yield Static(self.prompt)
            with Horizontal(id="dialog-buttons"):
                yield Button("Yes", variant="error", id="yes")
                yield Button("No", id="no")

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_confirm(self) -> None:
        self.dismiss(True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class HelpScreen(ModalScreen[None]):
    BINDINGS: ClassVar[list[tuple[str, str, str]]] = [
        ("escape", "close", "Close"),
        ("?", "close", "Close"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog", classes="help-dialog"):
            yield Label("ntfy-tui keys", id="dialog-title")
            yield Static(
                """[bold cyan]Navigation[/]
  ↑/↓ or j/k       move through events
  tab              move between panels
  enter            inspect highlighted event

[bold cyan]Topics[/]
  a                subscribe to a topic
  r                refresh server cache/history
  s                pause or resume the selected live stream
  n                toggle native OS notifications

[bold cyan]Inspection[/]
  /                focus search
  f                focus state filter
  e                focus event-type filter
  y                copy raw event JSON
  o                open click/attachment/action URL

[bold cyan]Publishing and notification state[/]
  p                focus publish composer
  c                clear/mark selected notification read on the server
  x                delete selected notification sequence (asks first)

[bold cyan]General[/]
  d                toggle light/dark chrome
  ?                this help
  q                quit
""",
                id="help-text",
            )
            with Horizontal(id="dialog-buttons"):
                yield Button("Close", variant="primary", id="close")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "close":
            self.dismiss(None)


class MetricCard(Static):
    def __init__(self, label: str, *, id: str, accent: str = "#79aaff") -> None:
        super().__init__("", id=id, classes="metric")
        self.label = label
        self.accent = accent
        self.value: str | int = 0

    def set_value(self, value: str | int, note: str = "") -> None:
        self.value = value
        suffix = f"\n[dim]{escape(note)}[/]" if note else ""
        self.update(
            f"[bold {self.accent}]{escape(str(value))}[/]  [dim]{escape(self.label)}[/]{suffix}"
        )


class NtfyTuiApp(App[None]):
    TITLE = "ntfy-tui"
    SUB_TITLE = "notifications, inspect everything"
    ENABLE_COMMAND_PALETTE = False

    BINDINGS: ClassVar[list[tuple[str, str, str]]] = [
        ("q", "quit", "quit"),
        ("a", "add_subscription", "add"),
        ("r", "refresh", "refresh"),
        ("s", "toggle_stream", "stream"),
        ("n", "toggle_notifications", "native"),
        ("slash", "focus_search", "search"),
        ("f", "focus_state", "state"),
        ("e", "focus_event_filter", "event"),
        ("p", "focus_publish", "publish"),
        ("c", "clear_selected", "clear"),
        ("x", "delete_selected", "delete"),
        ("o", "open_selected", "open"),
        ("y", "copy_selected", "copy"),
        ("d", "toggle_dark", "dark"),
        ("question_mark", "help", "help"),
    ]

    CSS = """
    Screen {
        background: #0a0f1d;
        color: #d5def0;
    }
    Header {
        background: #111a2e;
        color: #8ad7ff;
    }
    Footer {
        background: #111a2e;
    }
    #main {
        height: 1fr;
    }
    #sidebar {
        width: 34;
        min-width: 28;
        background: #0d1526;
        border-right: solid #273b60;
        padding: 0 1;
    }
    .section-label {
        color: #8ad7ff;
        text-style: bold;
        padding: 1 0 0 0;
    }
    #topics {
        height: 1fr;
        border: round #2b456f;
        background: #0d1526;
        margin-bottom: 1;
    }
    #connection-panel {
        height: 8;
        border: round #2b456f;
        padding: 0 1;
        background: #101b31;
    }
    #content {
        width: 1fr;
        padding: 0 1;
    }
    #metrics {
        height: 5;
        margin-top: 1;
    }
    .metric {
        width: 1fr;
        border: round #2b456f;
        background: #101b31;
        content-align: center middle;
        margin-right: 1;
    }
    .metric:last-of-type {
        margin-right: 0;
    }
    #sparkline-panel {
        width: 30;
        border: round #2b456f;
        background: #101b31;
        padding: 0 1;
    }
    #activity {
        height: 3;
    }
    #toolbar {
        height: 3;
        margin: 0 0 1 0;
    }
    #search {
        width: 1fr;
        margin-right: 1;
    }
    #state-filter {
        width: 18;
        margin-right: 1;
    }
    #event-filter {
        width: 20;
    }
    #events {
        height: 1fr;
        border: round #2b456f;
        background: #0d1526;
    }
    #inspector {
        height: 17;
        min-height: 12;
        margin-bottom: 1;
        border: round #2b456f;
        background: #0d1526;
    }
    #detail-scroll {
        padding: 0 1;
    }
    #detail {
        padding: 1;
    }
    #raw-json {
        height: 1fr;
    }
    .publish-grid {
        height: 1fr;
    }
    .publish-input {
        height: 1;
        margin-bottom: 0;
    }
    #pub-message {
        height: 4;
        border: round #2b456f;
    }
    #publish-meta-row, #publish-link-row, #publish-state-row, #publish-actions-row {
        height: 3;
    }
    #dialog {
        width: 64;
        max-width: 90%;
        height: auto;
        max-height: 90%;
        border: thick #79aaff;
        background: #101b31;
        padding: 1 2;
    }
    .help-dialog {
        width: 76;
    }
    #dialog-title {
        color: #8ad7ff;
        text-style: bold;
        padding-bottom: 1;
    }
    #dialog Input {
        margin-bottom: 1;
    }
    #dialog-note {
        color: #9aa8bf;
        padding: 1 0;
    }
    #dialog-buttons {
        height: 3;
        align-horizontal: right;
    }
    #dialog-buttons Button {
        margin-left: 1;
    }
    #help-text {
        height: auto;
        max-height: 30;
        overflow-y: auto;
    }
    """

    def __init__(self, config: AppConfig, config_path: Path | None = None) -> None:
        super().__init__()
        self.config = config
        self.config_path = config_path or default_config_path()
        self.store = ArchiveStore(config.archive_path)
        self.notifier = NativeNotifier(enabled=config.native_notifications)
        self.runtimes: dict[str, TopicRuntime] = {}
        self.selected_key: str | None = None
        self.selected_server: str | None = None
        self.selected_archive_topic: tuple[str, str] | None = None
        self.selected_event_key: str | None = None
        self.event_index: dict[str, NtfyEvent] = {}
        self._refresh_lock = asyncio.Lock()

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            with Vertical(id="sidebar"):
                yield Label("SERVERS / TOPICS", classes="section-label")
                yield Tree("ntfy", id="topics")
                yield Label("CONNECTIONS", classes="section-label")
                yield Static("No subscriptions yet. Press [bold]a[/].", id="connection-panel")
            with Vertical(id="content"):
                with Horizontal(id="metrics"):
                    yield MetricCard("events", id="metric-events", accent="#8ad7ff")
                    yield MetricCard("active", id="metric-active", accent="#7ef29d")
                    yield MetricCard("cleared", id="metric-cleared", accent="#f5c97b")
                    yield MetricCard("deleted", id="metric-deleted", accent="#ff6b7a")
                    with Vertical(id="sparkline-panel"):
                        yield Label("activity · 60m")
                        yield Sparkline([], min_color="#273b60", max_color="#8ad7ff", id="activity")
                with Horizontal(id="toolbar"):
                    yield Input(
                        placeholder="filter title, body, tags, id, sequence…  (/)", id="search"
                    )
                    yield Select(
                        [
                            ("all states", "all"),
                            ("active", "active"),
                            ("cleared", "cleared"),
                            ("deleted", "deleted"),
                            ("superseded", "superseded"),
                        ],
                        value="all",
                        allow_blank=False,
                        id="state-filter",
                    )
                    yield Select(
                        [
                            ("all events", "all"),
                            ("messages", "message"),
                            ("clear events", "message_clear"),
                            ("delete events", "message_delete"),
                        ],
                        value="all",
                        allow_blank=False,
                        id="event-filter",
                    )
                yield DataTable(id="events", zebra_stripes=True, cursor_type="row")
                with TabbedContent(initial="detail-tab", id="inspector"):
                    with TabPane("Detail", id="detail-tab"), VerticalScroll(id="detail-scroll"):
                        yield Static(
                            "Select an event to inspect its full metadata, lifecycle state, links and payload.",
                            id="detail",
                        )
                    with TabPane("Raw JSON", id="raw-tab"):
                        yield TextArea("", language="json", read_only=True, id="raw-json")
                    with (
                        TabPane("Publish", id="publish-tab"),
                        VerticalScroll(classes="publish-grid"),
                    ):
                        yield Input(
                            placeholder="title",
                            id="pub-title",
                            classes="publish-input",
                            compact=True,
                        )
                        yield TextArea("", placeholder="message", id="pub-message")
                        with Horizontal(id="publish-meta-row"):
                            yield Input(
                                placeholder="priority 1-5",
                                id="pub-priority",
                                classes="publish-input",
                                compact=True,
                            )
                            yield Input(
                                placeholder="tags comma,separated",
                                id="pub-tags",
                                classes="publish-input",
                                compact=True,
                            )
                        with Horizontal(id="publish-link-row"):
                            yield Input(
                                placeholder="click URL",
                                id="pub-click",
                                classes="publish-input",
                                compact=True,
                            )
                            yield Input(
                                placeholder="local file to attach",
                                id="pub-file",
                                classes="publish-input",
                                compact=True,
                            )
                        with Horizontal(id="publish-state-row"):
                            yield Input(
                                placeholder="sequence id for update (optional)",
                                id="pub-sequence",
                                classes="publish-input",
                                compact=True,
                            )
                            yield Input(
                                placeholder="actions header (optional)",
                                id="pub-actions",
                                classes="publish-input",
                                compact=True,
                            )
                        with Horizontal(id="publish-actions-row"):
                            yield Button(
                                "Publish to selected topic", variant="primary", id="publish-send"
                            )
                            yield Button("Clear form", id="publish-clear")
        yield Footer()

    async def on_mount(self) -> None:
        table = self.query_one("#events", DataTable)
        table.add_columns("time", "st", "event", "p", "topic", "title", "message", "tags")
        tree = self.query_one("#topics", Tree)
        tree.show_root = False
        for sub in self.config.subscriptions:
            self.add_runtime(sub)
        self.rebuild_tree()
        if not self.runtimes:
            self.notify("Press a to subscribe to your first ntfy topic", title="ntfy-tui")
        else:
            self.run_worker(self.bootstrap(), name="bootstrap", exit_on_error=False)
        self.refresh_table()
        self.update_status_panel()

    async def bootstrap(self) -> None:
        await self.refresh_all()
        for runtime in self.runtimes.values():
            self.start_stream(runtime)
        self.run_worker(self.sync_archive_feeds(), name="archive-sync", exit_on_error=False)
        self.set_interval(
            900,
            lambda: self.run_worker(
                self.sync_archive_feeds(), name="archive-sync", exit_on_error=False
            ),
        )

    async def sync_archive_feeds(self) -> None:
        if not self.config.archive_feeds:
            return
        total = 0
        errors: list[str] = []
        for feed in self.config.archive_feeds:
            try:
                total += await sync_feed(
                    self.store,
                    feed.url,
                    feed.server,
                    ca_bundle=feed.ca_bundle or self.config.ca_bundle,
                )
            except Exception as exc:
                errors.append(f"{feed.url}: {exc}")
        if total:
            self.refresh_table()
            self.rebuild_tree()
            self.notify(f"{total} events replicated from server archive", title="archive synced")
        for error in errors:
            self.notify(error, title="archive feed failed", severity="error")

    async def on_unmount(self) -> None:
        for runtime in self.runtimes.values():
            if runtime.worker is not None:
                runtime.worker.cancel()
            await runtime.client.close()
        self.store.close()

    def make_client(self, sub: Subscription) -> NtfyClient:
        ca_bundle = sub.ca_bundle or self.config.ca_bundle
        return NtfyClient(
            sub.server,
            token=sub.token,
            username=sub.username,
            password=sub.password,
            ca_bundle=ca_bundle,
        )

    def add_runtime(self, sub: Subscription) -> TopicRuntime:
        runtime = self.runtimes.get(sub.key)
        if runtime is None:
            runtime = TopicRuntime(subscription=sub, client=self.make_client(sub))
            self.runtimes[sub.key] = runtime
        return runtime

    def rebuild_tree(self) -> None:
        tree = self.query_one("#topics", Tree)
        tree.clear()
        by_server: dict[str, list[TopicRuntime]] = {}
        runtime_keys = set(self.runtimes)
        archive_by_server: dict[str, list[dict[str, object]]] = {}
        for row in self.store.topics():
            key = f"{row['server']}|{row['topic']}"
            if key in runtime_keys:
                continue
            host = str(row["server"]).split("://", 1)[-1]
            archive_by_server.setdefault(host, []).append(row)
        for runtime in self.runtimes.values():
            host = runtime.subscription.server.split("://", 1)[-1]
            by_server.setdefault(host, []).append(runtime)
        hosts = set(by_server) | set(archive_by_server)
        if not hosts:
            tree.root.add_leaf("No topics — press a", data={"type": "empty"})
            return
        all_node = tree.root.add("◈ all topics", data={"type": "all"}, expand=True)
        all_node.allow_expand = False
        for host in sorted(hosts):
            server_node = tree.root.add(
                f"▣ {host}", data={"type": "server", "host": host}, expand=True
            )
            for runtime in sorted(by_server.get(host, []), key=lambda r: r.subscription.topic):
                label = Text()
                label.append(self.status_icon(runtime) + " ", style=self.status_style(runtime))
                label.append(runtime.subscription.topic)
                if runtime.paused:
                    label.append("  paused", style="dim")
                server_node.add_leaf(label, data={"type": "topic", "key": runtime.key})
            for row in sorted(archive_by_server.get(host, []), key=lambda r: str(r["topic"])):
                label = Text()
                label.append("▫ ", style="#8992a6")
                label.append(str(row["topic"]))
                label.append("  archive", style="dim")
                server_node.add_leaf(
                    label,
                    data={
                        "type": "archive-topic",
                        "server": str(row["server"]),
                        "topic": str(row["topic"]),
                    },
                )

    def status_icon(self, runtime: TopicRuntime) -> str:
        if runtime.paused:
            return "‖"
        return {"live": "●", "syncing": "◍", "connecting": "◌", "error": "✕", "idle": "○"}.get(
            runtime.status, "○"
        )

    def status_style(self, runtime: TopicRuntime) -> str:
        if runtime.paused:
            return "#f5c97b"
        return {
            "live": "#7ef29d",
            "syncing": "#8ad7ff",
            "connecting": "#f5c97b",
            "error": "#ff6b7a",
            "idle": "#8992a6",
        }.get(runtime.status, "#8992a6")

    def update_status_panel(self) -> None:
        if not self.runtimes:
            self.query_one("#connection-panel", Static).update(
                "No subscriptions yet. Press [bold]a[/]."
            )
            return
        lines: list[str] = []
        for runtime in sorted(self.runtimes.values(), key=lambda r: r.subscription.label):
            style = self.status_style(runtime)
            lines.append(
                f"[{style}]{self.status_icon(runtime)}[/] [bold]{escape(runtime.subscription.label)}[/]"
            )
            detail = runtime.last_error or runtime.status
            if runtime.last_event_id:
                detail += f" · last {runtime.last_event_id}"
            lines.append(f"  [dim]{escape(detail)}[/]")
        self.query_one("#connection-panel", Static).update("\n".join(lines))

    def scoped(self) -> tuple[str | None, str | None]:
        if self.selected_key:
            runtime = self.runtimes.get(self.selected_key)
            if runtime is not None:
                return runtime.subscription.server, runtime.subscription.topic
        if self.selected_archive_topic:
            return self.selected_archive_topic
        if self.selected_server:
            return self.selected_server, None
        return None, None

    def refresh_table(self) -> None:
        server, topic = self.scoped()
        state = str(self.query_one("#state-filter", Select).value or "all")
        event_type = str(self.query_one("#event-filter", Select).value or "all")
        query = self.query_one("#search", Input).value
        events = self.store.list_events(
            server=server,
            topic=topic,
            query=query,
            state=state,
            event_type=event_type,
            limit=self.config.max_rows,
        )
        table = self.query_one("#events", DataTable)
        table.clear()
        self.event_index.clear()
        for event in events:
            key = self.event_key(event)
            self.event_index[key] = event
            table.add_row(*self.row_cells(event), key=key)
        self.update_metrics(events)
        if events:
            table.move_cursor(row=0)

    def event_key(self, event: NtfyEvent) -> str:
        return f"{event.server}|{event.topic}|{event.id}"

    def row_cells(self, event: NtfyEvent) -> tuple[Any, ...]:
        state = event.archive_state or "unknown"
        state_text = Text(event.state_mark, style=STATE_COLORS.get(state, "#8992a6"))
        priority_text = Text(
            f"{event.priority_mark}{event.priority}",
            style=PRIORITY_COLORS.get(event.priority, "#b8c5dd"),
        )
        event_style = STATE_COLORS.get(event.event, "#b8c5dd") if event.is_control else "#b8c5dd"
        return (
            compact_text(utc_local_time(event.time)[11:], 12),
            state_text,
            Text(event.event.replace("message_", ""), style=event_style),
            priority_text,
            event.topic,
            compact_text(event.title or "", 42),
            event.body_preview,
            ",".join(event.tags),
        )

    def update_metrics(self, visible_events: list[NtfyEvent] | None = None) -> None:
        server, topic = self.scoped()
        counts = self.store.counts(server=server, topic=topic)
        self.query_one("#metric-events", MetricCard).set_value(
            counts["events"], f"{counts['messages']} messages"
        )
        self.query_one("#metric-active", MetricCard).set_value(counts["active"])
        self.query_one("#metric-cleared", MetricCard).set_value(counts["cleared"])
        self.query_one("#metric-deleted", MetricCard).set_value(counts["deleted"])
        events = (
            visible_events
            if visible_events is not None
            else self.store.list_events(server=server, topic=topic, limit=self.config.max_rows)
        )
        now = int(time.time())
        buckets = [0.0] * 60
        for event in events:
            age = now - event.time
            if 0 <= age < 3600:
                buckets[59 - age // 60] += 1.0
        self.query_one("#activity", Sparkline).data = buckets

    async def refresh_all(self) -> None:
        async with self._refresh_lock:
            await asyncio.gather(
                *(self.refresh_runtime(runtime) for runtime in list(self.runtimes.values())),
                return_exceptions=True,
            )
        await self.sync_archive_feeds()
        self.refresh_table()
        self.rebuild_tree()
        self.update_status_panel()

    async def refresh_runtime(self, runtime: TopicRuntime) -> None:
        runtime.status = "syncing"
        runtime.last_error = None
        self.update_status_panel()
        try:
            result = await runtime.client.history(
                runtime.subscription.topic, since=self.config.history_since, include_scheduled=True
            )
            new_count = self.store.put_events(result.events)
            if result.events:
                runtime.last_event_id = result.events[-1].id
            runtime.status = "live" if not runtime.paused else "idle"
            runtime.last_error = "server truncated history response" if result.truncated else None
            if result.truncated:
                self.notify(
                    "The server capped this history response; older cached messages were omitted.",
                    title="history truncated",
                    severity="warning",
                )
            elif new_count:
                self.notify(
                    f"{new_count} new events archived for {runtime.subscription.topic}",
                    title="history synced",
                )
        except Exception as exc:
            runtime.status = "error"
            runtime.last_error = str(exc)
            self.notify(
                str(exc), title=f"history failed: {runtime.subscription.topic}", severity="error"
            )

    def start_stream(self, runtime: TopicRuntime) -> None:
        if runtime.paused:
            return
        if runtime.worker is not None and not runtime.worker.is_finished:
            return
        runtime.worker = self.run_worker(
            self.stream_runtime(runtime),
            name=f"stream:{runtime.key}",
            group="streams",
            exit_on_error=False,
        )

    async def stream_runtime(self, runtime: TopicRuntime) -> None:
        backoff = 1.0
        while not runtime.paused:
            try:
                runtime.status = "connecting" if runtime.status != "live" else "live"
                runtime.last_error = None
                self.update_status_panel()
                async for event in runtime.client.stream_events(
                    runtime.subscription.topic, since=runtime.last_event_id
                ):
                    if event.event == "open":
                        runtime.status = "live"
                        backoff = 1.0
                        self.rebuild_tree()
                        self.update_status_panel()
                        continue
                    if event.event == "keepalive":
                        continue
                    if event.event not in STORED_EVENTS:
                        continue
                    if event.id:
                        runtime.last_event_id = event.id
                    is_new = self.store.put_event(event)
                    if is_new:
                        self.refresh_table()
                        if event.event == "message":
                            delivered = await self.notifier.send(event)
                            if not delivered and self.notifier.last_error:
                                runtime.last_error = (
                                    f"native notification: {self.notifier.last_error}"
                                )
                runtime.status = "connecting"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                runtime.status = "error"
                runtime.last_error = str(exc)
                self.rebuild_tree()
                self.update_status_panel()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    def current_event(self) -> NtfyEvent | None:
        if self.selected_event_key:
            selected = self.event_index.get(self.selected_event_key)
            if selected is not None:
                return selected
        table = self.query_one("#events", DataTable)
        if table.row_count == 0:
            return None
        try:
            row = table.ordered_rows[table.cursor_row]
            key = getattr(row.key, "value", str(row.key))
            return self.event_index.get(key)
        except Exception:
            return None

    def current_runtime(self) -> TopicRuntime | None:
        if self.selected_key and self.selected_key in self.runtimes:
            return self.runtimes[self.selected_key]
        event = self.current_event()
        if event:
            for runtime in self.runtimes.values():
                if (
                    runtime.subscription.server == event.server
                    and runtime.subscription.topic == event.topic
                ):
                    return runtime
        if len(self.runtimes) == 1:
            return next(iter(self.runtimes.values()))
        return None

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        data = event.node.data or {}
        if data.get("type") == "topic":
            self.selected_key = data.get("key")
            self.selected_server = None
            self.selected_archive_topic = None
        elif data.get("type") == "archive-topic":
            self.selected_key = None
            self.selected_server = None
            self.selected_archive_topic = (str(data.get("server")), str(data.get("topic")))
        elif data.get("type") == "server":
            self.selected_key = None
            self.selected_archive_topic = None
            host = data.get("host")
            matching = [
                r
                for r in self.runtimes.values()
                if r.subscription.server.split("://", 1)[-1] == host
            ]
            self.selected_server = matching[0].subscription.server if matching else None
        else:
            self.selected_key = None
            self.selected_server = None
            self.selected_archive_topic = None
        self.refresh_table()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = getattr(event.row_key, "value", str(event.row_key))
        self.selected_event_key = key
        ntfy_event = self.event_index.get(key)
        if ntfy_event:
            self.show_event(ntfy_event)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "search":
            self.refresh_table()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id in {"state-filter", "event-filter"}:
            self.refresh_table()

    def show_event(self, event: NtfyEvent) -> None:
        state = event.archive_state or "unknown"
        state_color = STATE_COLORS.get(state, "#8992a6")
        priority_color = PRIORITY_COLORS.get(event.priority, "#b8c5dd")
        lines = [
            f"[bold #8ad7ff]{escape(event.headline)}[/]",
            "",
            f"[bold]state[/]      [{state_color}]{event.state_mark} {escape(state)}[/]",
            f"[bold]event[/]      {escape(event.event)}",
            f"[bold]topic[/]      {escape(event.topic)}",
            f"[bold]server[/]     {escape(event.server)}",
            f"[bold]time[/]       {escape(utc_local_time(event.time))}",
            f"[bold]expires[/]    {escape(utc_local_time(event.expires))}",
            f"[bold]id[/]         {escape(event.id)}",
            f"[bold]sequence[/]   {escape(event.sequence_id or event.sequence_key)}",
            f"[bold]priority[/]   [{priority_color}]{event.priority_mark} {event.priority} · {event.priority_name}[/]",
            f"[bold]tags[/]       {escape(', '.join(event.tags) or '—')}",
        ]
        if event.click:
            lines.append(f"[bold]click[/]      [link]{escape(event.click)}[/link]")
        if event.icon:
            lines.append(f"[bold]icon[/]       {escape(event.icon)}")
        if event.attachment:
            lines.append("[bold]attachment[/]")
            for key, value in event.attachment.items():
                lines.append(f"  {escape(str(key))}: {escape(str(value))}")
        if event.actions:
            lines.append("[bold]actions[/]")
            for action in event.actions:
                lines.append(f"  {escape(json.dumps(action, ensure_ascii=False))}")
        lines.extend(["", "[bold]message[/]", escape(event.message or "—")])
        if event.is_control:
            related = self.related_events(event)
            if related:
                lines.extend(["", "[bold]known notification versions for this sequence[/]"])
                for item in related[:6]:
                    lines.append(
                        f"  {utc_local_time(item.time)} · {item.event} · {escape(item.headline)}"
                    )
        self.query_one("#detail", Static).update("\n".join(lines))
        self.query_one("#raw-json", TextArea).text = event.raw_json()

    def related_events(self, event: NtfyEvent) -> list[NtfyEvent]:
        events = self.store.list_events(server=event.server, topic=event.topic, limit=10_000)
        return [e for e in events if e.sequence_key == event.sequence_key and e.id != event.id]

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "publish-send":
            await self.publish_from_form()
        elif event.button.id == "publish-clear":
            self.clear_publish_form()

    def clear_publish_form(self) -> None:
        for widget_id in [
            "#pub-title",
            "#pub-priority",
            "#pub-tags",
            "#pub-click",
            "#pub-file",
            "#pub-sequence",
            "#pub-actions",
        ]:
            self.query_one(widget_id, Input).value = ""
        self.query_one("#pub-message", TextArea).text = ""

    async def publish_from_form(self) -> None:
        runtime = self.current_runtime()
        if runtime is None:
            self.notify("Select a topic before publishing", title="publish", severity="error")
            return
        message = self.query_one("#pub-message", TextArea).text
        if not message.strip():
            self.notify("Message is required", title="publish", severity="error")
            return
        priority_raw = self.query_one("#pub-priority", Input).value.strip()
        priority: int | None = None
        if priority_raw:
            try:
                priority = int(priority_raw)
            except ValueError:
                self.notify(
                    "Priority must be a number from 1 to 5", title="publish", severity="error"
                )
                return
            if priority not in range(1, 6):
                self.notify(
                    "Priority must be a number from 1 to 5", title="publish", severity="error"
                )
                return
        try:
            result = await runtime.client.publish(
                runtime.subscription.topic,
                message,
                title=self.query_one("#pub-title", Input).value.strip() or None,
                priority=priority,
                tags=self.query_one("#pub-tags", Input).value.strip() or None,
                click=self.query_one("#pub-click", Input).value.strip() or None,
                sequence_id=self.query_one("#pub-sequence", Input).value.strip() or None,
                actions=self.query_one("#pub-actions", Input).value.strip() or None,
                file_path=self.query_one("#pub-file", Input).value.strip() or None,
            )
            published = NtfyEvent.from_payload(result, server=runtime.subscription.server)
            if published.event in STORED_EVENTS:
                self.store.put_event(published)
            self.notify(f"Published to {runtime.subscription.topic}", title="publish")
            self.clear_publish_form()
            self.refresh_table()
        except Exception as exc:
            self.notify(str(exc), title="publish failed", severity="error")

    def action_add_subscription(self) -> None:
        self.push_screen(
            AddSubscriptionScreen(self.config.default_server), self._subscription_added
        )

    def _subscription_added(self, sub: Subscription | None) -> None:
        if sub is None:
            return
        self.config.upsert_subscription(sub)
        try:
            self.config.save(self.config_path)
        except Exception as exc:
            self.notify(f"Subscription added but config was not saved: {exc}", severity="warning")
        runtime = self.add_runtime(sub)
        self.selected_key = runtime.key
        self.rebuild_tree()
        self.run_worker(
            self._initialize_runtime(runtime), name=f"init:{runtime.key}", exit_on_error=False
        )

    async def _initialize_runtime(self, runtime: TopicRuntime) -> None:
        await self.refresh_runtime(runtime)
        self.start_stream(runtime)
        self.refresh_table()
        self.rebuild_tree()
        self.update_status_panel()

    def action_refresh(self) -> None:
        self.run_worker(self.refresh_selected_or_all(), name="refresh", exit_on_error=False)

    async def refresh_selected_or_all(self) -> None:
        runtime = self.current_runtime() if self.selected_key else None
        if runtime is None:
            await self.refresh_all()
        else:
            await self.refresh_runtime(runtime)
            self.refresh_table()
            self.rebuild_tree()
            self.update_status_panel()

    def action_toggle_stream(self) -> None:
        runtime = self.current_runtime()
        if runtime is None:
            self.notify("Select a topic first", title="stream", severity="warning")
            return
        runtime.paused = not runtime.paused
        if runtime.paused:
            if runtime.worker is not None:
                runtime.worker.cancel()
            runtime.status = "idle"
        else:
            runtime.status = "connecting"
            self.start_stream(runtime)
        self.rebuild_tree()
        self.update_status_panel()

    def action_toggle_notifications(self) -> None:
        self.notifier.enabled = not self.notifier.enabled
        self.config.native_notifications = self.notifier.enabled
        with contextlib.suppress(Exception):
            self.config.save(self.config_path)
        self.notify(
            "Native notifications enabled"
            if self.notifier.enabled
            else "Native notifications disabled",
            title="notifications",
        )

    def action_focus_search(self) -> None:
        self.query_one("#search", Input).focus()

    def action_focus_state(self) -> None:
        self.query_one("#state-filter", Select).focus()

    def action_focus_event_filter(self) -> None:
        self.query_one("#event-filter", Select).focus()

    def action_focus_publish(self) -> None:
        self.query_one("#inspector", TabbedContent).active = "publish-tab"
        self.query_one("#pub-title", Input).focus()

    def action_copy_selected(self) -> None:
        event = self.current_event()
        if event is None:
            return
        self.copy_to_clipboard(event.raw_json())
        self.notify("Raw event JSON copied", title="clipboard")

    def action_open_selected(self) -> None:
        event = self.current_event()
        if event is None:
            return
        urls = event.action_urls()
        if not urls:
            self.notify("Selected event has no click, attachment or action URL", severity="warning")
            return
        webbrowser.open(urls[0])
        self.notify(urls[0], title="opened")

    def action_clear_selected(self) -> None:
        event = self.current_event()
        runtime = self.current_runtime()
        if event is None or runtime is None:
            self.notify("Select an event first", title="clear", severity="warning")
            return
        sequence_id = event.sequence_key
        self.run_worker(
            self.clear_or_delete(runtime, sequence_id, delete=False),
            name="clear-event",
            exit_on_error=False,
        )

    def action_delete_selected(self) -> None:
        event = self.current_event()
        runtime = self.current_runtime()
        if event is None or runtime is None:
            self.notify("Select an event first", title="delete", severity="warning")
            return
        sequence_id = event.sequence_key
        prompt = (
            f"Delete notification sequence [bold]{escape(sequence_id)}[/] on "
            f"{escape(runtime.subscription.label)}?\n\n"
            "This emits a server-side message_delete event."
        )
        self.push_screen(
            ConfirmScreen(prompt),
            lambda confirmed: self._delete_confirmed(confirmed, runtime, sequence_id),
        )

    def _delete_confirmed(self, confirmed: bool, runtime: TopicRuntime, sequence_id: str) -> None:
        if confirmed:
            self.run_worker(
                self.clear_or_delete(runtime, sequence_id, delete=True),
                name="delete-event",
                exit_on_error=False,
            )

    async def clear_or_delete(
        self, runtime: TopicRuntime, sequence_id: str, *, delete: bool
    ) -> None:
        try:
            if delete:
                payload = await runtime.client.delete(runtime.subscription.topic, sequence_id)
            else:
                payload = await runtime.client.clear(runtime.subscription.topic, sequence_id)
            event = NtfyEvent.from_payload(payload, server=runtime.subscription.server)
            if event.event in STORED_EVENTS:
                self.store.put_event(event)
                runtime.last_event_id = event.id or runtime.last_event_id
            self.refresh_table()
            self.notify(
                f"{'Deleted' if delete else 'Cleared'} {sequence_id}",
                title="notification state",
            )
        except Exception as exc:
            self.notify(str(exc), title="state change failed", severity="error")

    def action_toggle_dark(self) -> None:
        self.dark = not self.dark

    def action_help(self) -> None:
        self.push_screen(HelpScreen())
