"""Merchant memory: what this merchant was classified as last time.

This is Phase 6 pulled forward, because it is what makes a 300-item backlog
tractable - the same handful of names recur dozens of times.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ..db import utcnow


@dataclass(frozen=True)
class MerchantRule:
    merchant_normalized: str
    category_id: int | None
    category_name: str | None
    suggested_name: str | None
    hit_count: int


def get(conn: sqlite3.Connection, merchant_normalized: str | None) -> MerchantRule | None:
    if not merchant_normalized:
        return None
    row = conn.execute(
        """SELECT m.merchant_normalized, m.category_id, m.suggested_name, m.hit_count,
                  c.name AS category_name
           FROM merchant_rules m LEFT JOIN categories c ON c.id = m.category_id
           WHERE m.merchant_normalized = ?""",
        (merchant_normalized,),
    ).fetchone()
    if not row:
        return None
    return MerchantRule(row["merchant_normalized"], row["category_id"],
                        row["category_name"], row["suggested_name"], row["hit_count"])


def record(
    conn: sqlite3.Connection,
    merchant_normalized: str | None,
    category_id: int | None,
    suggested_name: str | None,
) -> None:
    """Learn from a classification the user just confirmed."""
    if not merchant_normalized:
        return
    conn.execute(
        """INSERT INTO merchant_rules
               (merchant_normalized, category_id, suggested_name, hit_count, last_used_utc)
           VALUES (?, ?, ?, 1, ?)
           ON CONFLICT (merchant_normalized) DO UPDATE SET
               category_id = excluded.category_id,
               suggested_name = excluded.suggested_name,
               hit_count = merchant_rules.hit_count + 1,
               last_used_utc = excluded.last_used_utc""",
        (merchant_normalized, category_id, suggested_name, utcnow()),
    )


def count_pending_for_merchant(conn: sqlite3.Connection, merchant_normalized: str | None) -> int:
    """How many other pending transactions share this merchant.

    Drives the "apply to all N from this merchant" shortcut.
    """
    if not merchant_normalized:
        return 0
    return int(conn.execute(
        """SELECT COUNT(*) n FROM transactions
           WHERE status = 'pending_classification' AND merchant_normalized = ?""",
        (merchant_normalized,),
    ).fetchone()["n"])


def pending_ids_for_merchant(conn: sqlite3.Connection, merchant_normalized: str) -> list[int]:
    return [int(r["id"]) for r in conn.execute(
        """SELECT id FROM transactions
           WHERE status = 'pending_classification' AND merchant_normalized = ?""",
        (merchant_normalized,),
    )]
