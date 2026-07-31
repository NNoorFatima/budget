"""Gmail access: OAuth desktop flow + read-only message fetching.

Google's libraries are imported lazily so that offline commands (`status`,
`quarantine`, `parse-file`) keep working before dependencies are installed.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterator

from .config import Settings
from .parser import html_to_text

# Read-only. This system never sends, deletes, or labels mail.
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


@dataclass(frozen=True)
class FetchedMessage:
    gmail_message_id: str
    gmail_thread_id: str
    from_addr: str
    subject: str
    internal_date_ms: int
    body_text: str

    @property
    def received_at_utc(self) -> datetime:
        return datetime.fromtimestamp(self.internal_date_ms / 1000, tz=timezone.utc)


class GmailAuthError(RuntimeError):
    pass


def _google_imports():
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise GmailAuthError(
            "Google API libraries are missing. Install them with:\n"
            "  pip install -r requirements.txt"
        ) from exc
    return Request, Credentials, InstalledAppFlow


def get_credentials(settings: Settings, *, allow_interactive: bool = True):
    """Load cached credentials, refreshing or running the consent flow as needed."""
    Request, Credentials, InstalledAppFlow = _google_imports()

    creds = None
    if settings.token_path.is_file():
        creds = Credentials.from_authorized_user_file(str(settings.token_path), SCOPES)

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        if not allow_interactive:
            raise GmailAuthError(
                "No valid Gmail token. Run `python -m budget auth` once from a "
                "machine with a browser."
            )
        if not settings.credentials_path.is_file():
            raise GmailAuthError(
                f"OAuth client file not found at {settings.credentials_path}.\n"
                "Create a Desktop-app OAuth client in Google Cloud Console, enable "
                "the Gmail API, download the JSON, and save it there."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(settings.credentials_path), SCOPES)
        creds = flow.run_local_server(port=0)

    settings.token_path.parent.mkdir(parents=True, exist_ok=True)
    settings.token_path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def build_service(settings: Settings, *, allow_interactive: bool = True):
    try:
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise GmailAuthError(
            "Google API libraries are missing. Install them with:\n"
            "  pip install -r requirements.txt"
        ) from exc

    creds = get_credentials(settings, allow_interactive=allow_interactive)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def build_query(senders: tuple[str, ...], after_epoch: int | None) -> str:
    """Gmail search query restricted to NayaPay senders since `after_epoch`."""
    sender_clause = " OR ".join(f"from:{s}" for s in senders)
    query = f"({sender_clause})" if len(senders) > 1 else sender_clause
    if after_epoch is not None:
        query += f" after:{after_epoch}"
    return query


def list_message_ids(service, query: str, *, max_results: int | None = None) -> list[str]:
    """All message ids matching the query, following pagination."""
    ids: list[str] = []
    page_token = None
    while True:
        response = (
            service.users()
            .messages()
            .list(userId="me", q=query, pageToken=page_token, maxResults=500)
            .execute()
        )
        ids.extend(m["id"] for m in response.get("messages", []))
        page_token = response.get("nextPageToken")
        if not page_token or (max_results and len(ids) >= max_results):
            break
    return ids[:max_results] if max_results else ids


def _decode(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def _walk_parts(payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield payload
    for part in payload.get("parts", []) or []:
        yield from _walk_parts(part)


# NayaPay's multipart/alternative carries a 1-byte text/plain part (a single
# space) next to a ~33 KB text/html body. Preferring text/plain because it
# merely *exists* therefore discards the entire email, so a plain part has to
# earn its place by actually containing something.
_MIN_USEFUL_PLAIN_CHARS = 40


def extract_body(payload: dict[str, Any]) -> str:
    """Return the richest available body text.

    text/plain is preferred when it holds real content, since it needs no
    lossy tag stripping. A stub or placeholder plain part falls through to the
    HTML alternative.
    """
    plain: list[str] = []
    html: list[str] = []
    for part in _walk_parts(payload):
        data = (part.get("body") or {}).get("data")
        if not data:
            continue
        mime = part.get("mimeType", "")
        if mime == "text/plain":
            plain.append(_decode(data))
        elif mime == "text/html":
            html.append(_decode(data))

    plain_text = "\n".join(plain).strip()
    if len(plain_text) >= _MIN_USEFUL_PLAIN_CHARS:
        return plain_text
    if html:
        return html_to_text("\n".join(html))
    return plain_text


def fetch_message(service, message_id: str) -> FetchedMessage:
    raw = service.users().messages().get(userId="me", id=message_id, format="full").execute()
    payload = raw.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    return FetchedMessage(
        gmail_message_id=raw["id"],
        gmail_thread_id=raw.get("threadId", ""),
        from_addr=headers.get("from", ""),
        subject=headers.get("subject", ""),
        internal_date_ms=int(raw.get("internalDate", 0)),
        body_text=extract_body(payload),
    )
