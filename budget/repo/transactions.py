"""Reads and writes for transactions and their classifications."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ..db import utcnow
from ..models import Classification, Transaction

# Only debits awaiting enrichment belong in the queue. Credits, reversals and
# reversed originals are deliberately excluded - see schema.sql.
PENDING = "pending_classification"

_COLUMNS = """id, direction, amount_minor, currency, occurred_at_utc, status,
              merchant_raw, merchant_normalized, merchant_category, transaction_type,
              payment_method, account_tail, fee_minor, external_txn_id,
              possible_duplicate_of"""


def _row_to_transaction(row: sqlite3.Row) -> Transaction:
    return Transaction(
        id=row["id"],
        direction=row["direction"],
        amount_minor=row["amount_minor"],
        currency=row["currency"],
        occurred_at=datetime.fromisoformat(row["occurred_at_utc"]),
        status=row["status"],
        merchant_raw=row["merchant_raw"],
        merchant_normalized=row["merchant_normalized"],
        merchant_category=row["merchant_category"],
        transaction_type=row["transaction_type"],
        payment_method=row["payment_method"],
        account_tail=row["account_tail"],
        fee_minor=row["fee_minor"],
        external_txn_id=row["external_txn_id"],
        possible_duplicate_of=row["possible_duplicate_of"],
    )


def get(conn: sqlite3.Connection, transaction_id: int) -> Transaction | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM transactions WHERE id = ?", (transaction_id,)
    ).fetchone()
    return _row_to_transaction(row) if row else None


def _window(since: str | None, until: str | None) -> tuple[str, list]:
    """Optional half-open [since, until) filter on occurred_at_utc.

    Bounds arrive as UTC ISO strings already resolved from a local calendar
    month by `services.periods`, so this layer stays time-zone agnostic.
    """
    clause, params = "", []
    if since:
        clause += " AND occurred_at_utc >= ?"
        params.append(since)
    if until:
        clause += " AND occurred_at_utc < ?"
        params.append(until)
    return clause, params


def list_pending(
    conn: sqlite3.Connection, limit: int = 50, offset: int = 0,
    since: str | None = None, until: str | None = None,
) -> list[Transaction]:
    """Newest first: recent spending is the easiest to remember."""
    clause, params = _window(since, until)
    rows = conn.execute(
        f"""SELECT {_COLUMNS} FROM transactions
            WHERE status = ?{clause}
            ORDER BY occurred_at_utc DESC, id DESC LIMIT ? OFFSET ?""",
        (PENDING, *params, limit, offset),
    ).fetchall()
    return [_row_to_transaction(r) for r in rows]


def count_pending(
    conn: sqlite3.Connection, since: str | None = None, until: str | None = None
) -> int:
    clause, params = _window(since, until)
    return int(conn.execute(
        f"SELECT COUNT(*) n FROM transactions WHERE status = ?{clause}",
        (PENDING, *params),
    ).fetchone()["n"])


def next_pending_id(
    conn: sqlite3.Connection, after_id: int | None = None,
    since: str | None = None, until: str | None = None,
) -> int | None:
    """The transaction to show once the current one is dealt with."""
    clause, params = _window(since, until)
    row = conn.execute(
        f"""SELECT id FROM transactions
            WHERE status = ? AND (? IS NULL OR id != ?){clause}
            ORDER BY occurred_at_utc DESC, id DESC LIMIT 1""",
        (PENDING, after_id, after_id, *params),
    ).fetchone()
    return int(row["id"]) if row else None


def pending_occurrences(conn: sqlite3.Connection) -> list[tuple[datetime, int]]:
    """(when, amount) for every pending transaction, for grouping by month."""
    return [
        (datetime.fromisoformat(r["occurred_at_utc"]), r["amount_minor"])
        for r in conn.execute(
            "SELECT occurred_at_utc, amount_minor FROM transactions WHERE status = ?",
            (PENDING,),
        )
    ]


def counts_by_status(conn: sqlite3.Connection) -> dict[str, tuple[int, int]]:
    """status -> (count, total_minor)."""
    return {
        r["status"]: (r["n"], r["total"] or 0)
        for r in conn.execute(
            "SELECT status, COUNT(*) n, SUM(amount_minor) total FROM transactions GROUP BY status"
        )
    }


def set_status(conn: sqlite3.Connection, transaction_id: int, status: str) -> None:
    conn.execute(
        "UPDATE transactions SET status = ?, updated_at_utc = ? WHERE id = ?",
        (status, utcnow(), transaction_id),
    )


def save_classification(
    conn: sqlite3.Connection,
    transaction_id: int,
    expense_name: str,
    description: str | None,
    category_id: int | None,
    allocation_mode: str = "personal",
) -> None:
    """Insert or replace the user's enrichment for one transaction.

    Re-classifying overwrites the enrichment only. The bank-reported columns
    on `transactions` are never touched.
    """
    conn.execute(
        """INSERT INTO classifications
               (transaction_id, expense_name, description, category_id, allocation_mode)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (transaction_id) DO UPDATE SET
               expense_name = excluded.expense_name,
               description = excluded.description,
               category_id = excluded.category_id,
               allocation_mode = excluded.allocation_mode""",
        (transaction_id, expense_name, description, category_id, allocation_mode),
    )


def delete_classification(conn: sqlite3.Connection, transaction_id: int) -> None:
    conn.execute("DELETE FROM classifications WHERE transaction_id = ?", (transaction_id,))


def get_classification(conn: sqlite3.Connection, transaction_id: int) -> Classification | None:
    row = conn.execute(
        """SELECT c.transaction_id, c.expense_name, c.description, c.category_id,
                  c.allocation_mode, c.classified_at, cat.name AS category_name
           FROM classifications c LEFT JOIN categories cat ON cat.id = c.category_id
           WHERE c.transaction_id = ?""",
        (transaction_id,),
    ).fetchone()
    if not row:
        return None
    return Classification(
        transaction_id=row["transaction_id"],
        expense_name=row["expense_name"],
        description=row["description"],
        category_id=row["category_id"],
        category_name=row["category_name"],
        allocation_mode=row["allocation_mode"],
        classified_at=row["classified_at"],
    )


def recent_classified(
    conn: sqlite3.Connection, limit: int = 50
) -> list[tuple[Transaction, Classification]]:
    rows = conn.execute(
        f"""SELECT {_COLUMNS} FROM transactions
            WHERE status = 'classified' ORDER BY occurred_at_utc DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    result = []
    for row in rows:
        txn = _row_to_transaction(row)
        classification = get_classification(conn, txn.id)
        if classification:
            result.append((txn, classification))
    return result
