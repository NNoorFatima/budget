"""Phase 1 pipeline: fetch -> classify -> extract -> dedupe -> store.

Duplicate handling has two tiers, deliberately:

  Hard keys  - Gmail message id and the bank's own transaction id. A repeat
               here is definitively the same event, so it is skipped.
  Soft check - same normalized merchant, same amount, within a few minutes.
               This is only *flagged* (possible_duplicate_of), never blocked:
               two coffees at the same shop a minute apart are both real, and
               silently swallowing the second understates your spending.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Callable, Iterable

from . import db, gmail
from .config import Settings
from .gmail import FetchedMessage
from .parser import ParseError, classify_kind, parse_transaction

LAST_SYNC_KEY = "last_internal_date_ms"


class Outcome(str, Enum):
    INGESTED = "ingested"          # new transaction stored
    FLAGGED = "flagged"            # stored, but looks like a possible duplicate
    REVERSAL = "reversal"          # stored, and cancels an earlier transaction
    ALREADY_SEEN = "already_seen"  # this Gmail message was processed before
    DUPLICATE = "duplicate"        # different email, same bank transaction id
    IGNORED = "ignored"            # not a transaction email (OTP, promo, ...)
    QUARANTINED = "quarantined"    # looked like a transaction but would not parse


@dataclass(frozen=True)
class IngestResult:
    outcome: Outcome
    detail: str
    transaction_id: int | None = None


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _insert_email(
    conn: sqlite3.Connection,
    msg: FetchedMessage,
    kind: str,
    parse_status: str,
    parse_error: str | None = None,
) -> int:
    cursor = conn.execute(
        """INSERT INTO emails (gmail_message_id, gmail_thread_id, from_addr, subject,
                               internal_date_ms, received_at_utc, body_text, kind,
                               parse_status, parse_error, fetched_at_utc)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            msg.gmail_message_id, msg.gmail_thread_id, msg.from_addr, msg.subject,
            msg.internal_date_ms, _iso(msg.received_at_utc), msg.body_text, kind,
            parse_status, parse_error, db.utcnow(),
        ),
    )
    return int(cursor.lastrowid)


def _find_soft_duplicate(
    conn: sqlite3.Connection,
    merchant_normalized: str | None,
    amount_minor: int,
    currency: str,
    occurred_at: str,
    window_seconds: int,
) -> int | None:
    row = conn.execute(
        """SELECT id FROM transactions
           WHERE amount_minor = ? AND currency = ?
             AND IFNULL(merchant_normalized, '') = IFNULL(?, '')
             AND ABS(strftime('%s', occurred_at_utc) - strftime('%s', ?)) <= ?
             AND status NOT IN ('reversal', 'reversed')
           ORDER BY id DESC LIMIT 1""",
        (amount_minor, currency, merchant_normalized, occurred_at, window_seconds),
    ).fetchone()
    return int(row["id"]) if row else None


def _claim_pending_reversal(
    conn: sqlite3.Connection, parsed, txn_id: int, now: str
) -> int | None:
    """Link a reversal that was ingested before the transaction it cancels.

    Returns the reversal's row id when one was waiting, having marked this new
    transaction as reversed so it drops out of the budget.
    """
    if parsed.kind == "reversal" or not parsed.external_txn_id:
        return None
    waiting = conn.execute(
        """SELECT id FROM transactions
           WHERE status = 'reversal' AND reverses_transaction_id IS NULL
             AND reverses_external_id = ?
           ORDER BY id LIMIT 1""",
        (parsed.external_txn_id,),
    ).fetchone()
    if not waiting:
        return None
    conn.execute(
        "UPDATE transactions SET reverses_transaction_id = ?, updated_at_utc = ? WHERE id = ?",
        (txn_id, now, waiting["id"]),
    )
    conn.execute(
        "UPDATE transactions SET status = 'reversed', updated_at_utc = ? WHERE id = ?",
        (now, txn_id),
    )
    return int(waiting["id"])


def ingest_message(conn: sqlite3.Connection, msg: FetchedMessage, settings: Settings) -> IngestResult:
    """Process one email end to end. Idempotent: re-running is a no-op."""
    seen = conn.execute(
        "SELECT id, parse_status FROM emails WHERE gmail_message_id = ?",
        (msg.gmail_message_id,),
    ).fetchone()
    if seen:
        return IngestResult(Outcome.ALREADY_SEEN, f"email #{seen['id']} ({seen['parse_status']})")

    # Only successful movements of money are bookable. Failure notices, card
    # authorizations, OTPs and marketing are recorded for audit and dropped.
    kind = classify_kind(msg.subject, msg.body_text)
    if kind not in {"transaction", "reversal"}:
        with db.transaction(conn):
            _insert_email(conn, msg, kind, "ignored")
        return IngestResult(Outcome.IGNORED, f"kind={kind}")

    try:
        parsed = parse_transaction(
            msg.subject,
            msg.body_text,
            fallback_dt=msg.received_at_utc,
            timezone_name=settings.timezone,
        )
    except ParseError as exc:
        with db.transaction(conn):
            _insert_email(conn, msg, kind, "quarantined", str(exc))
        return IngestResult(Outcome.QUARANTINED, str(exc))

    occurred_at = _iso(parsed.occurred_at_utc)

    # Hard dedupe on the bank's own reference: the same transaction can arrive
    # twice (resend, forwarded copy) with different Gmail message ids.
    if parsed.external_txn_id:
        existing = conn.execute(
            "SELECT id FROM transactions WHERE external_txn_id = ?",
            (parsed.external_txn_id,),
        ).fetchone()
        if existing:
            with db.transaction(conn):
                _insert_email(conn, msg, kind, "duplicate",
                              f"external_txn_id {parsed.external_txn_id} -> txn #{existing['id']}")
            return IngestResult(Outcome.DUPLICATE, f"txn #{existing['id']}",
                                transaction_id=int(existing["id"]))

    # A reversal deliberately mirrors the merchant, amount and time of the
    # transaction it cancels, so the lookalike check would flag every single
    # one. Skipping it keeps the flag meaningful.
    soft_dup = None
    if parsed.kind != "reversal":
        soft_dup = _find_soft_duplicate(
            conn, parsed.merchant_normalized, parsed.amount_minor, parsed.currency,
            occurred_at, settings.dup_window_seconds,
        )

    # A reversal cancels an earlier transaction. Find the original it names so
    # the failed spend can be taken back out of the budget.
    reversed_row = None
    if parsed.kind == "reversal" and parsed.reverses_external_id:
        reversed_row = conn.execute(
            "SELECT id FROM transactions WHERE external_txn_id = ?",
            (parsed.reverses_external_id,),
        ).fetchone()

    if parsed.kind == "reversal":
        status = "reversal"
    elif parsed.direction == "debit":
        status = "pending_classification"
    else:
        # Credits are not expenses. They are recorded for completeness but
        # never enter the classification queue, so they cannot inflate spending.
        status = "credit_received"
    now = db.utcnow()

    with db.transaction(conn):
        email_id = _insert_email(conn, msg, kind, "parsed")
        cursor = conn.execute(
            """INSERT INTO transactions (
                   email_id, external_txn_id, direction, merchant_raw, merchant_normalized,
                   merchant_category, transaction_type, amount_minor, fee_minor, currency,
                   occurred_at_utc, payment_method, account_tail, balance_after_minor,
                   status, possible_duplicate_of, reverses_transaction_id,
                   reverses_external_id, created_at_utc, updated_at_utc)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                email_id, parsed.external_txn_id, parsed.direction, parsed.merchant_raw,
                parsed.merchant_normalized, parsed.merchant_category, parsed.transaction_type,
                parsed.amount_minor, parsed.fee_minor, parsed.currency, occurred_at,
                parsed.payment_method, parsed.account_tail, parsed.balance_after_minor,
                status, soft_dup, reversed_row["id"] if reversed_row else None,
                parsed.reverses_external_id, now, now,
            ),
        )
        txn_id = int(cursor.lastrowid)
        if reversed_row:
            conn.execute(
                "UPDATE transactions SET status = 'reversed', updated_at_utc = ? WHERE id = ?",
                (now, reversed_row["id"]),
            )
        # The other direction: a reversal already seen may have been waiting
        # for this transaction to show up.
        orphan = _claim_pending_reversal(conn, parsed, txn_id, now)

    if reversed_row:
        return IngestResult(Outcome.REVERSAL, f"cancels txn #{reversed_row['id']}",
                            transaction_id=txn_id)
    if parsed.kind == "reversal":
        return IngestResult(Outcome.REVERSAL, "original not seen yet", transaction_id=txn_id)
    if orphan:
        return IngestResult(Outcome.INGESTED, f"reversed by txn #{orphan}", transaction_id=txn_id)
    if soft_dup:
        return IngestResult(Outcome.FLAGGED, f"resembles txn #{soft_dup}", transaction_id=txn_id)
    return IngestResult(Outcome.INGESTED, status, transaction_id=txn_id)


def ingest_all(
    conn: sqlite3.Connection,
    messages: Iterable[FetchedMessage],
    settings: Settings,
    on_result: Callable[[FetchedMessage, IngestResult], None] | None = None,
) -> Counter:
    summary: Counter = Counter()
    highest_internal_date = 0
    for msg in messages:
        result = ingest_message(conn, msg, settings)
        summary[result.outcome.value] += 1
        highest_internal_date = max(highest_internal_date, msg.internal_date_ms)
        if on_result:
            on_result(msg, result)
    if highest_internal_date:
        previous = int(db.get_state(conn, LAST_SYNC_KEY, "0") or 0)
        db.set_state(conn, LAST_SYNC_KEY, str(max(previous, highest_internal_date)))
    return summary


def resolve_after_epoch(conn: sqlite3.Connection, settings: Settings, days: int | None = None) -> int:
    """Epoch seconds for the Gmail `after:` filter.

    Subsequent polls re-scan an overlap window rather than resuming exactly
    where they stopped, because delivery can lag the transaction. Re-fetched
    mail is free: the Gmail message id check makes ingestion idempotent.
    """
    if days is not None:
        return int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
    last_ms = db.get_state(conn, LAST_SYNC_KEY)
    if last_ms:
        last = datetime.fromtimestamp(int(last_ms) / 1000, tz=timezone.utc)
        return int((last - timedelta(hours=settings.overlap_hours)).timestamp())
    return int((datetime.now(timezone.utc) - timedelta(days=settings.lookback_days)).timestamp())


def poll_once(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    days: int | None = None,
    limit: int | None = None,
    on_result: Callable[[FetchedMessage, IngestResult], None] | None = None,
) -> Counter:
    service = gmail.build_service(settings, allow_interactive=False)
    query = gmail.build_query(settings.senders, resolve_after_epoch(conn, settings, days))
    message_ids = gmail.list_message_ids(service, query, max_results=limit)
    # Gmail lists newest-first. Ingesting in that order means a reversal is
    # processed before the transaction it cancels, so causally ordered events
    # are replayed oldest-first instead.
    message_ids.reverse()
    messages = (gmail.fetch_message(service, mid) for mid in message_ids)
    summary = ingest_all(conn, messages, settings, on_result)
    summary["scanned"] = len(message_ids)
    return summary
