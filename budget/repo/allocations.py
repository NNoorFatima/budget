"""Per-person shares of a transaction, and itemised bill lines.

Writes are replace-in-place: re-allocating a transaction clears the previous
set first, so a second attempt can never leave stale rows behind that would
break the "shares sum to the total" invariant.
"""

from __future__ import annotations

import sqlite3

from ..models import Allocation, ItemLine

SETTLED_SELF = "n/a"        # your own share is never owed to anyone
OUTSTANDING = "outstanding"
SETTLED = "settled"


def list_for_transaction(conn: sqlite3.Connection, transaction_id: int) -> list[Allocation]:
    rows = conn.execute(
        """SELECT a.person_id, a.amount_minor, a.settlement_status,
                  p.nickname, p.is_self
           FROM allocations a JOIN people p ON p.id = a.person_id
           WHERE a.transaction_id = ?
           ORDER BY p.is_self DESC, p.nickname COLLATE NOCASE""",
        (transaction_id,),
    ).fetchall()
    return [
        Allocation(
            person_id=r["person_id"],
            nickname=r["nickname"],
            amount_minor=r["amount_minor"],
            is_self=bool(r["is_self"]),
            settlement_status=r["settlement_status"],
        )
        for r in rows
    ]


def self_share(conn: sqlite3.Connection, transaction_id: int) -> int | None:
    """The part of this transaction that is actually your expense."""
    row = conn.execute(
        """SELECT a.amount_minor FROM allocations a JOIN people p ON p.id = a.person_id
           WHERE a.transaction_id = ? AND p.is_self = 1""",
        (transaction_id,),
    ).fetchone()
    return int(row["amount_minor"]) if row else None


def replace_for_transaction(
    conn: sqlite3.Connection,
    transaction_id: int,
    shares: list[tuple[int, int, bool]],
) -> None:
    """Set the allocation rows for a transaction. `shares` is (person_id, minor, is_self)."""
    conn.execute("DELETE FROM allocations WHERE transaction_id = ?", (transaction_id,))
    for person_id, amount_minor, is_self in shares:
        conn.execute(
            """INSERT INTO allocations
                   (transaction_id, person_id, amount_minor, settlement_status)
               VALUES (?, ?, ?, ?)""",
            (transaction_id, person_id, amount_minor,
             SETTLED_SELF if is_self else OUTSTANDING),
        )


def replace_items(
    conn: sqlite3.Connection,
    transaction_id: int,
    items: list[tuple[str, int, list[int]]],
) -> None:
    """Set the itemised lines. `items` is (name, minor, [person_id, ...])."""
    conn.execute(
        """DELETE FROM item_participants WHERE item_id IN
               (SELECT id FROM items WHERE transaction_id = ?)""",
        (transaction_id,),
    )
    conn.execute("DELETE FROM items WHERE transaction_id = ?", (transaction_id,))
    for name, amount_minor, person_ids in items:
        cursor = conn.execute(
            "INSERT INTO items (transaction_id, name, amount_minor) VALUES (?, ?, ?)",
            (transaction_id, name, amount_minor),
        )
        item_id = int(cursor.lastrowid)
        for person_id in person_ids:
            conn.execute(
                "INSERT OR IGNORE INTO item_participants (item_id, person_id) VALUES (?, ?)",
                (item_id, person_id),
            )


def list_items(conn: sqlite3.Connection, transaction_id: int) -> list[ItemLine]:
    rows = conn.execute(
        """SELECT i.id, i.name, i.amount_minor,
                  GROUP_CONCAT(p.nickname) AS who
           FROM items i
           LEFT JOIN item_participants ip ON ip.item_id = i.id
           LEFT JOIN people p ON p.id = ip.person_id
           WHERE i.transaction_id = ?
           GROUP BY i.id ORDER BY i.id""",
        (transaction_id,),
    ).fetchall()
    return [
        ItemLine(
            name=r["name"],
            amount_minor=r["amount_minor"],
            participants=tuple((r["who"] or "").split(",")) if r["who"] else (),
        )
        for r in rows
    ]


def set_settlement(
    conn: sqlite3.Connection, transaction_id: int, person_id: int, settled: bool
) -> None:
    """Phase 8 groundwork: mark one person's share repaid."""
    conn.execute(
        """UPDATE allocations SET settlement_status = ?, settled_at_utc = ?
           WHERE transaction_id = ? AND person_id = ?""",
        (SETTLED if settled else OUTSTANDING,
         "CURRENT_TIMESTAMP" if settled else None, transaction_id, person_id),
    )


def outstanding_by_person(conn: sqlite3.Connection) -> list[tuple[str, int, int]]:
    """(nickname, total owed, transaction count) for everyone who owes you."""
    rows = conn.execute(
        """SELECT p.nickname, SUM(a.amount_minor) total, COUNT(*) n
           FROM allocations a JOIN people p ON p.id = a.person_id
           WHERE a.settlement_status = ? AND p.is_self = 0
           GROUP BY p.id ORDER BY total DESC""",
        (OUTSTANDING,),
    ).fetchall()
    return [(r["nickname"], r["total"], r["n"]) for r in rows]
