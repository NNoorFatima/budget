"""ntfy.sh delivery.

A notification is a plain HTTP POST of the message body, with metadata in
headers. No dependency beyond the standard library.

Set up: install the ntfy app, subscribe to the same topic you configure in
BUDGET_NTFY_TOPIC. Anyone who knows the topic name can publish to it on the
public server, so use something unguessable.
"""

from __future__ import annotations

import logging
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10


class NtfyNotifier:
    name = "ntfy"

    def __init__(self, server: str, topic: str) -> None:
        self.server = server.rstrip("/")
        self.topic = topic

    @property
    def endpoint(self) -> str:
        return f"{self.server}/{self.topic}"

    def send(self, title: str, body: str, url: str | None = None) -> bool:
        headers = {
            # Headers must be latin-1 encodable; ntfy reads UTF-8 titles only
            # when they are explicitly encoded, so non-ASCII is dropped here.
            "Title": title.encode("ascii", "ignore").decode() or "NayaPay",
            "Tags": "money_with_wings",
            "Content-Type": "text/plain; charset=utf-8",
        }
        if url:
            # Tapping the notification opens straight into the classify page.
            headers["Click"] = url
            headers["Actions"] = f"view, Classify, {url}"

        request = urllib.request.Request(
            self.endpoint, data=body.encode("utf-8"), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return 200 <= response.status < 300
        except (urllib.error.URLError, OSError) as exc:
            # Offline, DNS failure, ntfy down - none of which should stop a poll.
            log.warning("ntfy notification failed: %s", exc)
            return False
