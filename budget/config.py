"""Configuration, loaded from environment with .env as a fallback layer.

Every path is resolved relative to the project root, so moving the whole
directory (or copying it to a VPS) needs no edits.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env reader. Real environment variables always win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        os.environ.setdefault(key, value)


def _path(key: str, default: str) -> Path:
    raw = Path(os.environ.get(key, default))
    return raw if raw.is_absolute() else (PROJECT_ROOT / raw)


def _int(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    db_path: Path
    credentials_path: Path
    token_path: Path
    senders: tuple[str, ...]
    lookback_days: int
    overlap_hours: int
    poll_interval: int
    timezone: str
    dup_window_seconds: int
    # Phase 2: web app and notifications
    web_host: str = "0.0.0.0"
    web_port: int = 8000
    base_url: str = "http://localhost:8000"
    notifier: str = "none"
    ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    project_root: Path = field(default=PROJECT_ROOT)

    @property
    def sample_dir(self) -> Path:
        return self.project_root / "samples"


def load_settings() -> Settings:
    _load_dotenv(PROJECT_ROOT / ".env")
    senders = os.environ.get("BUDGET_SENDERS", "nayapay.com")
    return Settings(
        db_path=_path("BUDGET_DB_PATH", "data/budget.db"),
        credentials_path=_path("BUDGET_GMAIL_CREDENTIALS", "secrets/credentials.json"),
        token_path=_path("BUDGET_GMAIL_TOKEN", "secrets/token.json"),
        senders=tuple(s.strip() for s in senders.split(",") if s.strip()),
        lookback_days=_int("BUDGET_LOOKBACK_DAYS", 30),
        overlap_hours=_int("BUDGET_OVERLAP_HOURS", 24),
        poll_interval=_int("BUDGET_POLL_INTERVAL", 300),
        timezone=os.environ.get("BUDGET_TIMEZONE", "Asia/Karachi"),
        dup_window_seconds=_int("BUDGET_DUP_WINDOW_SECONDS", 120),
        # Binds to all interfaces so the app is reachable from a phone on the
        # same network, and so the same build runs unchanged on a server.
        web_host=os.environ.get("BUDGET_WEB_HOST", "0.0.0.0"),
        web_port=_int("BUDGET_WEB_PORT", 8000),
        base_url=os.environ.get("BUDGET_BASE_URL", "http://localhost:8000").rstrip("/"),
        notifier=os.environ.get("BUDGET_NOTIFIER", "none"),
        ntfy_server=os.environ.get("BUDGET_NTFY_SERVER", "https://ntfy.sh"),
        ntfy_topic=os.environ.get("BUDGET_NTFY_TOPIC", ""),
    )
