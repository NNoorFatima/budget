"""Push notifications, behind a swappable interface.

`ntfy` is the default because it needs no HTTPS endpoint of your own, no
service worker and no keys - just the ntfy app and a secret topic name. The
same interface leaves room for Telegram or real Web Push later without
touching any caller.

Notification failures are never allowed to break ingestion: a dropped ping is
an annoyance, a crashed poller loses transactions.
"""

from __future__ import annotations

import logging
from typing import Protocol

from ..config import Settings

log = logging.getLogger(__name__)


class Notifier(Protocol):
    def send(self, title: str, body: str, url: str | None = None) -> bool:
        """Deliver one notification. Returns True when it was accepted."""


class NullNotifier:
    """Does nothing. Used when notifications are switched off."""

    name = "none"

    def send(self, title: str, body: str, url: str | None = None) -> bool:
        return False


def build_notifier(settings: Settings) -> Notifier:
    """Pick a notifier from configuration. Never raises."""
    choice = (settings.notifier or "none").lower()
    if choice == "ntfy":
        if not settings.ntfy_topic:
            log.warning("BUDGET_NOTIFIER=ntfy but BUDGET_NTFY_TOPIC is unset; "
                        "notifications are disabled.")
            return NullNotifier()
        from .ntfy import NtfyNotifier

        return NtfyNotifier(settings.ntfy_server, settings.ntfy_topic)
    return NullNotifier()
