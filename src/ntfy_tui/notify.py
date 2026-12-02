from __future__ import annotations

import asyncio
import shutil
import sys
from dataclasses import dataclass

from .models import NtfyEvent, compact_text


def _applescript_quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


@dataclass
class NativeNotifier:
    enabled: bool = True
    app_name: str = "ntfy-tui"

    def __post_init__(self) -> None:
        self._notifier = None
        self.last_error: str | None = None

    async def send(self, event: NtfyEvent) -> bool:
        if not self.enabled or event.event != "message":
            return False
        title = event.title or f"{event.topic} notification"
        body = compact_text(event.message or "", 240)
        if sys.platform == "darwin" and shutil.which("osascript"):
            if await self._send_macos(title, body):
                return True
        if await self._send_desktop_notifier(event, title, body):
            return True
        if sys.platform.startswith("linux") and shutil.which("notify-send"):
            return await self._send_notify_send(title, body)
        return False

    async def _send_macos(self, title: str, body: str) -> bool:
        script = (
            f'display notification "{_applescript_quote(body)}" '
            f'with title "{_applescript_quote(title)}"'
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                "osascript",
                "-e",
                script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                self.last_error = stderr.decode(errors="replace").strip()
            return proc.returncode == 0
        except Exception as exc:
            self.last_error = str(exc)
            return False

    async def _send_desktop_notifier(self, event: NtfyEvent, title: str, body: str) -> bool:
        try:
            if self._notifier is None:
                from desktop_notifier import DesktopNotifier

                self._notifier = DesktopNotifier(app_name=self.app_name)
            kwargs = {}
            try:
                from desktop_notifier import Urgency

                urgency = Urgency.Normal
                if event.priority >= 4:
                    urgency = Urgency.Critical
                elif event.priority <= 2:
                    urgency = Urgency.Low
                kwargs["urgency"] = urgency
            except Exception:
                pass
            await self._notifier.send(title=title, message=body, **kwargs)
            return True
        except Exception as exc:
            self.last_error = str(exc)
            return False

    async def _send_notify_send(self, title: str, body: str) -> bool:
        try:
            proc = await asyncio.create_subprocess_exec(
                "notify-send",
                title,
                body,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                self.last_error = stderr.decode(errors="replace").strip()
            return proc.returncode == 0
        except Exception as exc:
            self.last_error = str(exc)
            return False
