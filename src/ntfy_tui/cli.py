from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .client import NtfyClient
from .config import AppConfig, Subscription, default_config_path, sample_config
from .models import NtfyEvent, short_time
from .notify import NativeNotifier
from .store import STORED_EVENTS, ArchiveStore
from .sync import sync_feed

COMMANDS = {"tui", "listen", "history", "archive", "sync", "publish", "clear", "delete", "config"}


def add_auth_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--token", help="ntfy access token (Bearer auth)")
    parser.add_argument("--username", help="ntfy username for Basic auth")
    parser.add_argument("--password", help="ntfy password for Basic auth")
    parser.add_argument(
        "--ca-bundle",
        help="path to a PEM CA bundle for servers with self-signed/internal CA certificates",
    )


def client_from_args(args: argparse.Namespace) -> NtfyClient:
    return NtfyClient(
        args.server,
        token=getattr(args, "token", None),
        username=getattr(args, "username", None),
        password=getattr(args, "password", None),
        ca_bundle=getattr(args, "ca_bundle", None),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ntfy-tui",
        description="Rich terminal UI and CLI for ntfy topics, history, archives and notifications.",
    )
    parser.add_argument("--version", action="version", version=f"ntfy-tui {__version__}")
    sub = parser.add_subparsers(dest="command")

    tui = sub.add_parser("tui", help="launch the interactive terminal UI")
    tui.add_argument("--server", default=None, help="server for an ad-hoc subscription")
    tui.add_argument(
        "--topic", action="append", default=[], help="topic to subscribe to; repeatable"
    )
    add_auth_args(tui)
    tui.add_argument("--config", type=Path, default=None, help="config TOML path")

    listen = sub.add_parser("listen", help="stream one topic in the terminal")
    listen.add_argument("server")
    listen.add_argument("topic")
    listen.add_argument(
        "--since", default=None, help="replay cached messages since timestamp/duration/id/all"
    )
    listen.add_argument("--native", action=argparse.BooleanOptionalAction, default=True)
    add_auth_args(listen)

    history = sub.add_parser("history", help="fetch a topic's server-side cached history")
    history.add_argument("server")
    history.add_argument("topic")
    history.add_argument(
        "--since", default="all", help="all, latest, duration, Unix timestamp or message ID"
    )
    history.add_argument("--json", action="store_true", help="print a JSON array")
    history.add_argument("--no-scheduled", action="store_true", help="exclude scheduled messages")
    add_auth_args(history)

    archive = sub.add_parser("archive", help="inspect the local immutable archive")
    archive.add_argument("--server", default=None)
    archive.add_argument("--topic", default=None)
    archive.add_argument("--query", default="")
    archive.add_argument(
        "--state",
        default="all",
        choices=["all", "active", "cleared", "deleted", "superseded", "unknown"],
    )
    archive.add_argument(
        "--event", default="all", choices=["all", "message", "message_clear", "message_delete"]
    )
    archive.add_argument("--limit", type=int, default=200)
    archive.add_argument("--json", action="store_true")

    sub.add_parser(
        "sync", help="replicate configured permanent archive feeds into the local archive"
    )

    publish = sub.add_parser("publish", help="publish a message")
    publish.add_argument("server")
    publish.add_argument("topic")
    publish.add_argument("message")
    publish.add_argument("--title")
    publish.add_argument(
        "--priority", choices=["1", "2", "3", "4", "5", "min", "low", "default", "high", "urgent"]
    )
    publish.add_argument("--tags", help="comma-separated tags")
    publish.add_argument("--click", help="click URL")
    publish.add_argument("--icon", help="icon URL")
    publish.add_argument("--attach", help="attachment URL")
    publish.add_argument("--file", help="upload a local file as the attachment")
    publish.add_argument("--actions", help="ntfy Actions header value")
    publish.add_argument("--sequence-id", help="sequence ID for updates")
    publish.add_argument("--delay", help="scheduled delivery delay/time")
    publish.add_argument("--email", help="also send email to this address")
    publish.add_argument("--no-cache", action="store_true", help="do not cache server-side")
    publish.add_argument("--no-firebase", action="store_true", help="do not forward to Firebase")
    publish.add_argument("--markdown", action="store_true", help="render message as Markdown")
    add_auth_args(publish)

    clear = sub.add_parser("clear", help="mark a notification sequence as read/cleared")
    clear.add_argument("server")
    clear.add_argument("topic")
    clear.add_argument("sequence_id")
    add_auth_args(clear)

    delete = sub.add_parser("delete", help="delete a notification sequence")
    delete.add_argument("server")
    delete.add_argument("topic")
    delete.add_argument("sequence_id")
    add_auth_args(delete)

    config = sub.add_parser("config", help="show config path or write a sample config")
    config.add_argument("--path", action="store_true", help="print the config path")
    config.add_argument(
        "--write-sample", action="store_true", help="write a sample config if none exists"
    )
    return parser


def format_event(event: NtfyEvent) -> str:
    state = f"/{event.archive_state}" if event.archive_state else ""
    title = f" — {event.title}" if event.title else ""
    body = event.body_preview
    return f"{short_time(event.time)}  {event.event}{state}  p{event.priority}  {event.topic}{title}  {body}"


async def cmd_listen(args: argparse.Namespace) -> int:
    cfg = AppConfig.load()
    store = ArchiveStore(cfg.archive_path)
    notifier = NativeNotifier(enabled=args.native)
    async with client_from_args(args) as client:
        while True:
            try:
                async for event in client.stream_events(args.topic, since=args.since):
                    if event.event in STORED_EVENTS:
                        store.put_event(event)
                    if event.event == "message":
                        print(format_event(event), flush=True)
                        await notifier.send(event)
                    elif event.event in {"message_clear", "message_delete"}:
                        print(format_event(event), flush=True)
                print("stream ended; reconnecting in 3s", file=sys.stderr)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"stream error: {exc}; reconnecting in 3s", file=sys.stderr)
            await asyncio.sleep(3)


async def cmd_history(args: argparse.Namespace) -> int:
    cfg = AppConfig.load()
    store = ArchiveStore(cfg.archive_path)
    async with client_from_args(args) as client:
        result = await client.history(
            args.topic,
            since=args.since,
            include_scheduled=not args.no_scheduled,
        )
    store.put_events(result.events)
    if args.json:
        print(json.dumps([e.raw for e in result.events], indent=2, ensure_ascii=False))
    else:
        for event in sorted(result.events, key=lambda e: e.time, reverse=True):
            print(format_event(event))
        if result.truncated:
            print("server response truncated: X-Messages-Truncated=1", file=sys.stderr)
        print(f"# {len(result.events)} events fetched and archived", file=sys.stderr)
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    cfg = AppConfig.load()
    store = ArchiveStore(cfg.archive_path)
    events = store.list_events(
        server=args.server,
        topic=args.topic,
        query=args.query,
        state=args.state,
        event_type=args.event,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps([e.raw for e in events], indent=2, ensure_ascii=False))
    else:
        for event in events:
            print(format_event(event))
        print(f"# {len(events)} archived events", file=sys.stderr)
    return 0


async def cmd_sync(args: argparse.Namespace) -> int:
    cfg = AppConfig.load()
    if not cfg.archive_feeds:
        print("no [[archive_feeds]] configured", file=sys.stderr)
        return 1
    store = ArchiveStore(cfg.archive_path)
    total = 0
    for feed in cfg.archive_feeds:
        try:
            count = await sync_feed(
                store, feed.url, feed.server, ca_bundle=feed.ca_bundle or cfg.ca_bundle
            )
            print(f"{feed.url}: {count} new events replicated")
            total += count
        except Exception as exc:
            print(f"{feed.url}: error: {exc}", file=sys.stderr)
    print(f"# {total} new events archived", file=sys.stderr)
    return 0


async def cmd_publish(args: argparse.Namespace) -> int:
    async with client_from_args(args) as client:
        result = await client.publish(
            args.topic,
            args.message,
            title=args.title,
            priority=args.priority,
            tags=args.tags,
            click=args.click,
            icon=args.icon,
            attach=args.attach,
            actions=args.actions,
            sequence_id=args.sequence_id,
            cache=False if args.no_cache else None,
            firebase=False if args.no_firebase else None,
            markdown=True if args.markdown else None,
            delay=args.delay,
            email=args.email,
            file_path=args.file,
        )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


async def cmd_clear_or_delete(args: argparse.Namespace) -> int:
    async with client_from_args(args) as client:
        if args.command == "clear":
            result = await client.clear(args.topic, args.sequence_id)
        else:
            result = await client.delete(args.topic, args.sequence_id)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    path = default_config_path()
    if args.write_sample:
        if path.exists():
            print(f"config already exists: {path}", file=sys.stderr)
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sample_config(), encoding="utf-8")
        path.chmod(0o600)
        print(path)
        return 0
    if args.path or not args.write_sample:
        print(path)
    return 0


def cmd_tui(args: argparse.Namespace) -> int:
    from .app import NtfyTuiApp

    cfg = AppConfig.load(args.config)
    if args.topic:
        for topic in args.topic:
            cfg.upsert_subscription(
                Subscription(
                    server=args.server or cfg.default_server,
                    topic=topic,
                    token=args.token,
                    username=args.username,
                    password=args.password,
                    ca_bundle=args.ca_bundle,
                )
            )
    app = NtfyTuiApp(cfg, config_path=args.config or default_config_path())
    app.run()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not argv:
        args = parser.parse_args(["tui"])
    elif argv[0] not in COMMANDS and not argv[0].startswith("-"):
        parser.error(f"unknown command {argv[0]!r}")
    else:
        args = parser.parse_args(argv)

    try:
        if args.command == "tui":
            return cmd_tui(args)
        if args.command == "listen":
            return asyncio.run(cmd_listen(args))
        if args.command == "history":
            return asyncio.run(cmd_history(args))
        if args.command == "archive":
            return cmd_archive(args)
        if args.command == "sync":
            return asyncio.run(cmd_sync(args))
        if args.command == "publish":
            return asyncio.run(cmd_publish(args))
        if args.command in {"clear", "delete"}:
            return asyncio.run(cmd_clear_or_delete(args))
        if args.command == "config":
            return cmd_config(args)
        parser.print_help()
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"ntfy-tui: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
