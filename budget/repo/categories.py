"""Category reads and writes."""

from __future__ import annotations

import sqlite3

from ..models import Category


def _row(row: sqlite3.Row) -> Category:
    return Category(id=row["id"], name=row["name"],
                    is_builtin=bool(row["is_builtin"]), use_count=row["use_count"])


def list_active(conn: sqlite3.Connection) -> list[Category]:
    """Most-used first: on a phone the right category should be one tap away."""
    rows = conn.execute(
        """SELECT id, name, is_builtin, use_count FROM categories
           WHERE is_archived = 0 ORDER BY use_count DESC, name COLLATE NOCASE"""
    ).fetchall()
    return [_row(r) for r in rows]


def get(conn: sqlite3.Connection, category_id: int) -> Category | None:
    row = conn.execute(
        "SELECT id, name, is_builtin, use_count FROM categories WHERE id = ?", (category_id,)
    ).fetchone()
    return _row(row) if row else None


def get_by_name(conn: sqlite3.Connection, name: str) -> Category | None:
    row = conn.execute(
        """SELECT id, name, is_builtin, use_count FROM categories
           WHERE name = ? COLLATE NOCASE""", (name.strip(),)
    ).fetchone()
    return _row(row) if row else None


def create(conn: sqlite3.Connection, name: str) -> Category:
    """Create, or return the existing category if the name is already taken."""
    existing = get_by_name(conn, name)
    if existing:
        return existing
    cursor = conn.execute("INSERT INTO categories (name, is_builtin) VALUES (?, 0)",
                          (name.strip(),))
    return Category(id=int(cursor.lastrowid), name=name.strip(), is_builtin=False)


def rename(conn: sqlite3.Connection, category_id: int, name: str) -> None:
    conn.execute("UPDATE categories SET name = ? WHERE id = ?", (name.strip(), category_id))


def archive(conn: sqlite3.Connection, category_id: int, archived: bool = True) -> None:
    """Hide a category without deleting it, so past classifications survive."""
    conn.execute("UPDATE categories SET is_archived = ? WHERE id = ?",
                 (1 if archived else 0, category_id))


def bump_use(conn: sqlite3.Connection, category_id: int) -> None:
    conn.execute("UPDATE categories SET use_count = use_count + 1 WHERE id = ?", (category_id,))
