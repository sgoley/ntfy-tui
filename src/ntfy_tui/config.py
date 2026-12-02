from __future__ import annotations

import contextlib
import os
import re
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .client import normalize_server

APP_NAME = "ntfy-tui"
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def config_home() -> Path:
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / APP_NAME
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_NAME


def data_home() -> Path:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_NAME


def default_config_path() -> Path:
    return Path(os.environ.get("NTFY_TUI_CONFIG", config_home() / "config.toml")).expanduser()


def default_archive_path() -> Path:
    return Path(os.environ.get("NTFY_TUI_ARCHIVE", data_home() / "archive.sqlite3")).expanduser()


@dataclass(slots=True)
class Subscription:
    server: str
    topic: str
    token: str | None = None
    username: str | None = None
    password: str | None = None
    ca_bundle: str | None = None

    def __post_init__(self) -> None:
        self.server = normalize_server(self.server)
        self.topic = self.topic.strip()
        if not TOPIC_RE.match(self.topic):
            raise ValueError(
                f"invalid topic {self.topic!r}: use letters, numbers, underscores and hyphens"
            )

    @property
    def key(self) -> str:
        return f"{self.server}|{self.topic}"

    @property
    def label(self) -> str:
        host = self.server.split("://", 1)[-1]
        return f"{host}/{self.topic}"


@dataclass(slots=True)
class ArchiveFeed:
    """A permanent ntfy-archiver HTTP feed to replicate into the local archive."""

    url: str
    server: str
    ca_bundle: str | None = None

    def __post_init__(self) -> None:
        self.url = normalize_server(self.url)
        self.server = normalize_server(self.server)


@dataclass(slots=True)
class AppConfig:
    default_server: str = "https://ntfy.sh"
    native_notifications: bool = True
    history_since: str = "all"
    max_rows: int = 1000
    ca_bundle: str | None = None
    archive_path: Path = field(default_factory=default_archive_path)
    subscriptions: list[Subscription] = field(default_factory=list)
    archive_feeds: list[ArchiveFeed] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path | None = None) -> AppConfig:
        path = path or default_config_path()
        if not path.exists():
            return cls()
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        archive = data.get("archive_path")
        cfg = cls(
            default_server=normalize_server(data.get("default_server", "https://ntfy.sh")),
            native_notifications=bool(data.get("native_notifications", True)),
            history_since=str(data.get("history_since", "all")),
            max_rows=int(data.get("max_rows", 1000)),
            ca_bundle=data.get("ca_bundle") or None,
            archive_path=Path(archive).expanduser() if archive else default_archive_path(),
        )
        for item in data.get("subscriptions", []):
            if not isinstance(item, dict):
                continue
            cfg.subscriptions.append(
                Subscription(
                    server=str(item.get("server") or cfg.default_server),
                    topic=str(item.get("topic") or ""),
                    token=item.get("token") or None,
                    username=item.get("username") or None,
                    password=item.get("password") or None,
                    ca_bundle=item.get("ca_bundle") or None,
                )
            )
        for item in data.get("archive_feeds", []):
            if not isinstance(item, dict) or not item.get("url") or not item.get("server"):
                continue
            cfg.archive_feeds.append(
                ArchiveFeed(
                    url=str(item["url"]),
                    server=str(item["server"]),
                    ca_bundle=item.get("ca_bundle") or None,
                )
            )
        for topic in data.get("topics", []):
            cfg.subscriptions.append(Subscription(server=cfg.default_server, topic=str(topic)))
        deduped: dict[str, Subscription] = {sub.key: sub for sub in cfg.subscriptions}
        cfg.subscriptions = list(deduped.values())
        return cfg

    def save(self, path: Path | None = None) -> Path:
        path = path or default_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            f"default_server = {_toml_string(self.default_server)}",
            f"native_notifications = {str(self.native_notifications).lower()}",
            f"history_since = {_toml_string(self.history_since)}",
            f"max_rows = {self.max_rows}",
            f"archive_path = {_toml_string(str(self.archive_path))}",
        ]
        if self.ca_bundle:
            lines.append(f"ca_bundle = {_toml_string(self.ca_bundle)}")
        lines.append("")
        for feed in self.archive_feeds:
            lines.extend(
                [
                    "[[archive_feeds]]",
                    f"url = {_toml_string(feed.url)}",
                    f"server = {_toml_string(feed.server)}",
                ]
            )
            if feed.ca_bundle:
                lines.append(f"ca_bundle = {_toml_string(feed.ca_bundle)}")
            lines.append("")
        for sub in self.subscriptions:
            lines.extend(["[[subscriptions]]", f"server = {_toml_string(sub.server)}"])
            lines.append(f"topic = {_toml_string(sub.topic)}")
            if sub.token:
                lines.append(f"token = {_toml_string(sub.token)}")
            if sub.username:
                lines.append(f"username = {_toml_string(sub.username)}")
            if sub.password:
                lines.append(f"password = {_toml_string(sub.password)}")
            if sub.ca_bundle:
                lines.append(f"ca_bundle = {_toml_string(sub.ca_bundle)}")
            lines.append("")
        path.write_text("\n".join(lines), encoding="utf-8")
        with contextlib.suppress(OSError):
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        return path

    def upsert_subscription(self, subscription: Subscription) -> None:
        self.subscriptions = [s for s in self.subscriptions if s.key != subscription.key]
        self.subscriptions.append(subscription)


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sample_config() -> str:
    return """# ntfy-tui configuration
# Tokens and passwords are stored as plain text; this file is chmod 600 when ntfy-tui writes it.
default_server = "https://ntfy.sh"
native_notifications = true
history_since = "all"
max_rows = 1000

# Simple public topic:
# topics = ["announcements"]

# Authenticated topic:
# [[subscriptions]]
# server = "https://ntfy.example.com"
# topic = "homelab-trades"
# token = "tk_..."
# or:
# username = "user"
# password = "password"
#
# Self-signed / internal CA (e.g. Caddy local CA on a homelab server):
# ca_bundle = "~/.config/ntfy-tui/homelab-root-ca.crt"
#
# Permanent server-side archive feed (ntfy-archiver HTTP API):
# [[archive_feeds]]
# url = "https://ntfy-archive.homelab.internal"
# server = "https://ntfy.homelab.internal"
"""
