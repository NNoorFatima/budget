"""Archived months.

Archiving hides a whole calendar month from the queue, the month chips and
history. It is stored as one row per closed month rather than a flag on every
transaction, so restoring is a single delete and no bank-reported data is ever
mutated. See the `archived_months` comment in schema.sql for the reasoning.
"""

from __future__ import annotations

import sqlite3


def list_archived(conn: sqlite3.Connection) -> list[str]:
    """Every closed month, newest first."""
    rows = conn.execute("SELECT month FROM archived_months ORDER BY month DESC").fetchall()
    return [row["month"] for row in rows]


def is_archived(conn: sqlite3.Connection, month: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM archived_months WHERE month = ?", (month,)
    ).fetchone() is not None


def archive(conn: sqlite3.Connection, month: str) -> None:
    """Close a month. Idempotent, so a double tap is harmless."""
    conn.execute("INSERT OR IGNORE INTO archived_months (month) VALUES (?)", (month,))


def unarchive(conn: sqlite3.Connection, month: str) -> None:
    conn.execute("DELETE FROM archived_months WHERE month = ?", (month,))
