# ntfy-tui

A rich terminal UI and CLI for [ntfy](https://ntfy.sh): live topic subscriptions, native OS notifications, server-cache inspection, an append-only local archive, publishing, and notification lifecycle management.

![ntfy-tui screenshot](docs/assets/screenshot.svg)

## Features

- **Visually rich TUI** built with Textual: server/topic tree, connection health, activity sparkline, lifecycle metrics, filterable event table, detail inspector, raw JSON viewer, and publish composer.
- **Live subscriptions** over ntfy's JSON stream with automatic reconnect and incremental replay after disconnects.
- **Native OS notifications** for newly received messages on macOS, Linux, and Windows.
- **Full topic inspection**: fetch everything still in the server cache with `poll=1&since=all`, including scheduled messages and `message_clear` / `message_delete` control events when the server retains them.
- **Local lifecycle archive** in SQLite. Messages and lifecycle events you have seen remain inspectable after the server cache expires or after notifications are dismissed locally. If a publisher/server explicitly deletes a sequence, retained content for that sequence is redacted to honor ntfy deletion semantics while preserving the event history.
- **Lifecycle reconstruction**: active, cleared, deleted, and superseded states are derived by sequence ID, including notification updates that reuse a sequence ID.
- **Publishing**: title, priority, tags, click URL, external attachment URL, local file upload, sequence-ID updates, Markdown, delayed delivery, cache/Firebase controls, and raw action-button headers.
- **Notification state management**: clear/mark-read or delete notification sequences from the TUI or CLI.
- **Authenticated servers**: Bearer access tokens or username/password Basic auth.
- **Internal/self-signed CAs**: per-server custom CA bundles for homelab servers (e.g. Caddy local CA) without disabling TLS verification.
- **Permanent server archive replication**: sync an [ntfy-archiver](https://github.com/sgoley/homelab-stacks) HTTP feed into the local archive — full history of *every* topic on the server, even ones you never subscribed to.

## Install and run from GitHub

With [`uv`](https://docs.astral.sh/uv/):

```bash
uvx --from git+https://github.com/sgoley/ntfy-tui ntfy-tui
```

Install it persistently:

```bash
uv tool install git+https://github.com/sgoley/ntfy-tui
ntfy-tui
```

Or with `pipx`:

```bash
pipx install git+https://github.com/sgoley/ntfy-tui
ntfy-tui
```

Python 3.11+ is required.

## Quick start

Launch with an ad-hoc topic subscription:

```bash
ntfy-tui tui --server https://ntfy.sh --topic homelab-trades
```

Or write a sample config and edit it:

```bash
ntfy-tui config --write-sample
ntfy-tui config --path
```

Typical config:

```toml
default_server = "https://ntfy.sh"
native_notifications = true
history_since = "all"
max_rows = 1000

topics = ["public-alerts"]

[[subscriptions]]
server = "https://ntfy.example.com"
topic = "homelab-trades"
token = "tk_..."

# Homelab server with an internal CA (e.g. Caddy local CA):
[[subscriptions]]
server = "https://ntfy.homelab.internal"
topic = "homelab-trades"
ca_bundle = "~/.config/ntfy-tui/homelab-root-ca.crt"
```

A top-level `ca_bundle = "/path/to/root-ca.crt"` applies to every subscription without its own
`ca_bundle`. CLI commands accept the equivalent `--ca-bundle` flag:

```bash
ntfy-tui history https://ntfy.homelab.internal homelab-trades --ca-bundle ~/.config/ntfy-tui/homelab-root-ca.crt
```

For a Caddy-on-Docker homelab server, the root CA to copy out is typically
`caddy/pki/authorities/local/root.crt` inside the Caddy data volume, e.g.:

```bash
ssh myserver 'docker exec caddy cat /data/caddy/pki/authorities/local/root.crt' > ~/.config/ntfy-tui/homelab-root-ca.crt
```

The config path is `~/.config/ntfy-tui/config.toml` on macOS/Linux and `%APPDATA%\ntfy-tui\config.toml` on Windows, unless `NTFY_TUI_CONFIG` is set. Tokens and passwords are plain text in that file; files written by `ntfy-tui` are chmod `600`.

## TUI keys

| Key | Action |
| --- | --- |
| `a` | subscribe to a topic |
| `r` | refresh server cache/history |
| `s` | pause/resume selected live stream |
| `n` | toggle native OS notifications |
| `/` | focus search |
| `f` / `e` | focus state/event-type filters |
| `p` | open publish composer |
| `c` | clear/mark selected notification read on the server |
| `x` | delete selected notification sequence, after confirmation |
| `o` | open click, attachment, or action URL |
| `y` | copy raw event JSON |
| `d` | toggle light/dark chrome |
| `?` | help |
| `q` | quit |

## CLI

Fetch and archive everything currently in a topic's server-side cache:

```bash
ntfy-tui history https://ntfy.sh homelab-trades --since all
```

Inspect the local archive, including cleared notifications:

```bash
ntfy-tui archive --topic homelab-trades --state cleared
ntfy-tui archive --topic homelab-trades --event message_delete --json
```

Listen live with native notifications:

```bash
ntfy-tui listen https://ntfy.sh homelab-trades --native
```

Publish:

```bash
ntfy-tui publish https://ntfy.sh homelab-trades "Deploy finished" \
  --title "deploy" --priority high --tags deploy,ok

ntfy-tui publish https://ntfy.sh homelab-trades "50% complete" --sequence-id deploy-2026-12-02
ntfy-tui publish https://ntfy.sh files report --file ./report.pdf
```

Clear or delete a notification sequence:

```bash
ntfy-tui clear  https://ntfy.sh homelab-trades deploy-2026-12-02
ntfy-tui delete https://ntfy.sh homelab-trades deploy-2026-12-02
```

All server commands accept `--token`, or `--username` plus `--password`.

## Permanent server archive feeds

ntfy's server cache is finite, so long-term history needs a permanent record. If your server
runs the [ntfy-archiver sidecar](https://github.com/sgoley/homelab-stacks) (or anything exposing
the same read-only `/v1/events` + `/v1/stats` API), ntfy-tui can replicate it incrementally:

```toml
[[archive_feeds]]
url = "https://ntfy-archive.homelab.internal"
server = "https://ntfy.homelab.internal"   # server identity the events belong to
# ca_bundle optional; falls back to the top-level ca_bundle
```

The TUI syncs at startup, on refresh-all, and every 15 minutes. The CLI equivalent:

```bash
ntfy-tui sync
```

Replicated events land in the same local archive as live observations (deduplicated by message
ID), so every topic on the server — subscribed or not — becomes browsable, filterable and
lifecycle-annotated in the TUI tree. Sync is incremental via a server-side cursor, so repeating
it costs almost nothing.

## Inspection semantics and limits

ntfy servers cache messages for a server-configured period (commonly hours, not forever). `since=all` means **all messages still in that server's cache**, not all messages ever published. A response can also be size-capped; when that happens ntfy-tui surfaces the `X-Messages-Truncated` condition.

`message_clear` and `message_delete` events are control events emitted to subscribers. Current ntfy servers can cache and replay them, but replay is server/version/configuration dependent and can be eventually consistent. ntfy-tui therefore keeps its own append-only SQLite archive at:

- macOS/Linux: `~/.local/share/ntfy-tui/archive.sqlite3`
- Windows: `%LOCALAPPDATA%\ntfy-tui\archive.sqlite3`
- override with `NTFY_TUI_ARCHIVE` or `archive_path` in config

Everything ntfy-tui fetches or observes is retained there, subject to redaction when a `message_delete` event arrives. If another client cleared a notification before ntfy-tui ever observed it and the server does not replay that control event, the cleared **state** cannot be reconstructed; the original notification content is still shown whenever it remains in the server cache.

## Native notification notes

- macOS: uses `osascript` first, avoiding unsigned-Python notification-center restrictions; `desktop-notifier` is the fallback.
- Linux: uses `desktop-notifier`/DBus with a `notify-send` fallback.
- Windows: uses `desktop-notifier` and WinRT.
- OS-level focus/do-not-disturb settings can still suppress display.

## Development

```bash
git clone https://github.com/sgoley/ntfy-tui
cd ntfy-tui
uv sync
uv run pytest -q
uv run ruff check .
uv run ntfy-tui
```

The package uses `src/ntfy_tui/`:

- `client.py` — async ntfy API client
- `app.py` — Textual TUI
- `cli.py` — argparse CLI
- `store.py` — SQLite archive and lifecycle reconstruction
- `notify.py` — native OS notifications
- `config.py` — TOML configuration

## License

MIT
