"""The people you split expenses with.

Nicknames are the identity: they are what you type on a phone, and they are
reused across transactions so "Ali" always means the same person.
"""

from __future__ import annotations

import sqlite3

from ..models import Person

SELF_NICKNAME = "me"


def _row(row: sqlite3.Row) -> Person:
    return Person(
        id=row["id"],
        nickname=row["nickname"],
        display_name=row["display_name"],
        relationship=row["relationship"],
        is_self=bool(row["is_self"]),
    )


def list_all(conn: sqlite3.Connection) -> list[Person]:
    """You first, then everyone else alphabetically."""
    rows = conn.execute(
        """SELECT id, nickname, display_name, relationship, is_self FROM people
           ORDER BY is_self DESC, nickname COLLATE NOCASE"""
    ).fetchall()
    return [_row(r) for r in rows]


def get(conn: sqlite3.Connection, person_id: int) -> Person | None:
    row = conn.execute(
        "SELECT id, nickname, display_name, relationship, is_self FROM people WHERE id = ?",
        (person_id,),
    ).fetchone()
    return _row(row) if row else None


def get_by_nickname(conn: sqlite3.Connection, nickname: str) -> Person | None:
    row = conn.execute(
        """SELECT id, nickname, display_name, relationship, is_self FROM people
           WHERE nickname = ? COLLATE NOCASE""",
        (nickname.strip(),),
    ).fetchone()
    return _row(row) if row else None


def ensure(conn: sqlite3.Connection, nickname: str) -> Person:
    """Get the person with this nickname, creating them if new.

    Splitting with someone for the first time should not require a separate
    "add person" step on a phone.
    """
    nickname = nickname.strip()
    if not nickname:
        raise ValueError("nickname cannot be empty")
    existing = get_by_nickname(conn, nickname)
    if existing:
        return existing
    cursor = conn.execute("INSERT INTO people (nickname) VALUES (?)", (nickname,))
    return Person(id=int(cursor.lastrowid), nickname=nickname)


def self_person(conn: sqlite3.Connection) -> Person:
    """You. Seeded by schema.sql, recreated if it was ever removed."""
    row = conn.execute(
        """SELECT id, nickname, display_name, relationship, is_self FROM people
           WHERE is_self = 1 LIMIT 1"""
    ).fetchone()
    if row:
        return _row(row)
    cursor = conn.execute(
        "INSERT INTO people (nickname, display_name, is_self) VALUES (?, ?, 1)",
        (SELF_NICKNAME, "Me"),
    )
    return Person(id=int(cursor.lastrowid), nickname=SELF_NICKNAME,
                  display_name="Me", is_self=True)


def rename(conn: sqlite3.Connection, person_id: int, nickname: str) -> None:
    conn.execute("UPDATE people SET nickname = ? WHERE id = ?", (nickname.strip(), person_id))
