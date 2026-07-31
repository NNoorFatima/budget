"""Splitting a transaction between people (Phase 3) and validating it (Phase 4).

The calculation is pure - no database - so every rounding rule is testable on
its own. `apply()` at the bottom is the only part that writes.

Two invariants hold for every mode:

* **Shares sum exactly to the transaction total.** Never total-1 paisa from
  rounding, never a silently dropped remainder. `split_evenly` uses a
  largest-remainder rule and the leftover goes to you, so you absorb the extra
  paisa rather than the ledger disagreeing with the bank.
* **Every share belongs to a real person row.** Splitting four ways without
  naming anyone still records who owes what, using a shared `others` bucket,
  rather than storing your share alone and losing the difference.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .. import db
from ..models import ItemLine
from ..money import split_evenly
from ..repo import allocations as allocations_repo
from ..repo import people as people_repo
from ..repo import transactions as transactions_repo

PERSONAL = "personal"
EQUAL = "equal_split"
UNEQUAL = "unequal_split"
ITEMIZED = "itemized"
MODES = (PERSONAL, EQUAL, UNEQUAL, ITEMIZED)

MODE_LABELS = {
    PERSONAL: "Just me",
    EQUAL: "Split equally",
    UNEQUAL: "Different amounts",
    ITEMIZED: "Itemised",
}

# Bucket for people in a split who were never named.
OTHERS_NICKNAME = "others"
SELF = "me"

MAX_PEOPLE = 50


class AllocationError(ValueError):
    """The split does not add up, or is otherwise unusable."""

    def __init__(self, message: str, difference_minor: int = 0) -> None:
        super().__init__(message)
        self.difference_minor = difference_minor


@dataclass(frozen=True)
class Share:
    nickname: str
    amount_minor: int
    is_self: bool = False


@dataclass(frozen=True)
class Plan:
    """A validated split, ready to persist."""

    mode: str
    shares: tuple[Share, ...]
    items: tuple[ItemLine, ...] = ()

    @property
    def total_minor(self) -> int:
        return sum(s.amount_minor for s in self.shares)

    @property
    def self_share_minor(self) -> int:
        return sum(s.amount_minor for s in self.shares if s.is_self)

    @property
    def owed_to_you_minor(self) -> int:
        return sum(s.amount_minor for s in self.shares if not s.is_self)


# --------------------------------------------------------------------- modes


def personal(total_minor: int) -> Plan:
    return Plan(PERSONAL, (Share(SELF, total_minor, True),))


def equal(total_minor: int, people_count: int, nicknames: list[str] | None = None) -> Plan:
    """Split `total_minor` between `people_count` people, including you."""
    if people_count < 1:
        raise AllocationError("Split between at least one person.")
    if people_count > MAX_PEOPLE:
        raise AllocationError(f"That is more than {MAX_PEOPLE} people.")

    named = _clean_nicknames(nicknames or [], exclude_self=True)
    if len(named) > people_count - 1:
        raise AllocationError(
            f"You named {len(named)} other people but said {people_count} in total "
            f"(including you). Increase the count or remove a name.")

    # Your share is first, so it receives the rounding remainder.
    amounts = split_evenly(total_minor, people_count)
    shares = [Share(SELF, amounts[0], True)]
    for index, nickname in enumerate(named):
        shares.append(Share(nickname, amounts[index + 1], False))

    unnamed = people_count - 1 - len(named)
    if unnamed > 0:
        rest = sum(amounts[1 + len(named):])
        shares.append(Share(OTHERS_NICKNAME, rest, False))

    return _validated(Plan(EQUAL, tuple(shares)), total_minor)


def unequal(total_minor: int, entries: list[tuple[str, int]]) -> Plan:
    """Explicit per-person amounts. You may be absent if you owe nothing."""
    if not entries:
        raise AllocationError("Add at least one person.")
    if len(entries) > MAX_PEOPLE:
        raise AllocationError(f"That is more than {MAX_PEOPLE} people.")

    merged: dict[str, int] = {}
    for nickname, amount_minor in entries:
        nickname = (nickname or "").strip()
        if not nickname:
            raise AllocationError("Every row needs a nickname.")
        if amount_minor < 0:
            raise AllocationError(f"{nickname}'s amount cannot be negative.")
        # Same nickname twice is a slip, not two people - fold them together.
        merged[nickname] = merged.get(nickname, 0) + amount_minor

    shares = tuple(
        Share(nickname, amount, _is_self(nickname)) for nickname, amount in merged.items()
    )
    return _validated(Plan(UNEQUAL, shares), total_minor)


def itemized(total_minor: int, items: list[ItemLine]) -> Plan:
    """Per-item costs, each divided equally between whoever shared that item."""
    if not items:
        raise AllocationError("Add at least one item.")

    totals: dict[str, int] = {}
    cleaned: list[ItemLine] = []

    for item in items:
        name = (item.name or "").strip()
        if not name:
            raise AllocationError("Every item needs a name.")
        if item.amount_minor <= 0:
            raise AllocationError(f"'{name}' needs a price above zero.")

        participants = _clean_nicknames(list(item.participants))
        if not participants:
            raise AllocationError(f"Choose who shared '{name}'.")

        # Put yourself first so you absorb the rounding remainder.
        ordered = ([n for n in participants if _is_self(n)] +
                   [n for n in participants if not _is_self(n)])
        for nickname, amount in zip(ordered, split_evenly(item.amount_minor, len(ordered))):
            totals[nickname] = totals.get(nickname, 0) + amount

        cleaned.append(ItemLine(name, item.amount_minor, tuple(ordered)))

    items_total = sum(item.amount_minor for item in cleaned)
    if items_total != total_minor:
        difference = total_minor - items_total
        raise AllocationError(
            f"The items add up to {_fmt(items_total)}, but the transaction was "
            f"{_fmt(total_minor)}. {_describe(difference)}",
            difference_minor=difference)

    shares = tuple(
        Share(nickname, amount, _is_self(nickname)) for nickname, amount in totals.items()
    )
    return _validated(Plan(ITEMIZED, shares, tuple(cleaned)), total_minor)


# ---------------------------------------------------------------- validation


def _validated(plan: Plan, total_minor: int) -> Plan:
    """Phase 4: the shares must reconcile with what the bank reported."""
    difference = total_minor - plan.total_minor
    if difference != 0:
        raise AllocationError(
            f"The shares add up to {_fmt(plan.total_minor)}, but the transaction "
            f"was {_fmt(total_minor)}. {_describe(difference)}",
            difference_minor=difference)
    return plan


def _describe(difference_minor: int) -> str:
    if difference_minor > 0:
        return f"{_fmt(difference_minor)} is unaccounted for."
    return f"{_fmt(-difference_minor)} too much has been allocated."


def _fmt(minor: int) -> str:
    from ..money import format_minor

    return format_minor(minor)


def _is_self(nickname: str) -> bool:
    return nickname.strip().lower() in {SELF, "self", "i"}


def _clean_nicknames(nicknames: list[str], exclude_self: bool = False) -> list[str]:
    """Trim, drop blanks, de-duplicate case-insensitively, preserve order."""
    seen: set[str] = set()
    result: list[str] = []
    for raw in nicknames:
        nickname = (raw or "").strip()
        if not nickname:
            continue
        if exclude_self and _is_self(nickname):
            continue
        key = nickname.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(SELF if _is_self(nickname) else nickname)
    return result


def parse_people_list(text: str) -> list[str]:
    """'Ali, Noor; Ahmed' -> ['Ali', 'Noor', 'Ahmed']."""
    return _clean_nicknames([part for chunk in (text or "").split(",")
                             for part in chunk.split(";")])


# -------------------------------------------------------------- persistence


def apply(conn: sqlite3.Connection, transaction_id: int, plan: Plan) -> Plan:
    """Persist a validated plan, replacing any previous allocation.

    Re-checks against the stored amount rather than trusting the caller, so a
    stale form cannot write a split that disagrees with the bank.
    """
    txn = transactions_repo.get(conn, transaction_id)
    if txn is None:
        raise AllocationError(f"No transaction #{transaction_id}.")
    _validated(plan, txn.amount_minor)

    with db.transaction(conn):
        self_person = people_repo.self_person(conn)
        resolved: list[tuple[int, int, bool]] = []
        person_ids: dict[str, int] = {SELF: self_person.id}

        for share in plan.shares:
            if share.is_self:
                person_id = self_person.id
            else:
                person_id = people_repo.ensure(conn, share.nickname).id
            person_ids[share.nickname] = person_id
            resolved.append((person_id, share.amount_minor, share.is_self))

        allocations_repo.replace_for_transaction(conn, transaction_id, resolved)

        item_rows = []
        for item in plan.items:
            ids = [person_ids.get(n) or people_repo.ensure(conn, n).id
                   for n in item.participants]
            item_rows.append((item.name, item.amount_minor, ids))
        allocations_repo.replace_items(conn, transaction_id, item_rows)

        conn.execute(
            "UPDATE classifications SET allocation_mode = ? WHERE transaction_id = ?",
            (plan.mode, transaction_id),
        )
    return plan
