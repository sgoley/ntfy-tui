import os

from ntfy_tui.config import AppConfig, ArchiveFeed, Subscription


def test_config_roundtrip(tmp_path):
    path = tmp_path / "config.toml"
    cfg = AppConfig(default_server="https://ntfy.example.com", native_notifications=False)
    cfg.upsert_subscription(
        Subscription(server="https://ntfy.example.com", topic="alerts", token="tk_test")
    )
    cfg.save(path)
    loaded = AppConfig.load(path)
    assert loaded.default_server == "https://ntfy.example.com"
    assert loaded.native_notifications is False
    assert len(loaded.subscriptions) == 1
    assert loaded.subscriptions[0].topic == "alerts"
    assert loaded.subscriptions[0].token == "tk_test"
    if os.name != "nt":
        assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_topic_validation():
    try:
        Subscription(server="https://ntfy.example.com", topic="bad topic")
    except ValueError as exc:
        assert "invalid topic" in str(exc)
    else:
        raise AssertionError("expected invalid topic")


def test_ca_bundle_roundtrip(tmp_path):
    path = tmp_path / "config.toml"
    cfg = AppConfig(ca_bundle="~/ca/root.crt")
    cfg.upsert_subscription(
        Subscription(
            server="https://ntfy.example.com", topic="alerts", ca_bundle="/etc/homelab/root.crt"
        )
    )
    cfg.save(path)
    loaded = AppConfig.load(path)
    assert loaded.ca_bundle == "~/ca/root.crt"
    assert loaded.subscriptions[0].ca_bundle == "/etc/homelab/root.crt"


def test_archive_feed_roundtrip(tmp_path):
    path = tmp_path / "config.toml"
    cfg = AppConfig()
    cfg.archive_feeds.append(
        ArchiveFeed(
            url="https://ntfy-archive.homelab.internal",
            server="https://ntfy.homelab.internal",
            ca_bundle="/ca/root.crt",
        )
    )
    cfg.save(path)
    loaded = AppConfig.load(path)
    assert len(loaded.archive_feeds) == 1
    feed = loaded.archive_feeds[0]
    assert feed.url == "https://ntfy-archive.homelab.internal"
    assert feed.server == "https://ntfy.homelab.internal"
    assert feed.ca_bundle == "/ca/root.crt"
