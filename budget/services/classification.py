"""Classifying a transaction: the core Phase 2 operation.

Every write goes through here so the four side effects always happen together
- store the enrichment, move the transaction out of the queue, bump the
category's usage count, and teach merchant memory.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from .. import db
from ..models import Transaction
from ..repo import categories as categories_repo
from ..repo import merchants as merchants_repo
from ..repo import months as months_repo
from ..repo import allocations as allocations_repo
from ..repo import transactions as transactions_repo
from . import allocation, periods

CLASSIFIED = "classified"
SKIPPED = "ignored"


class ClassificationError(ValueError):
    """The submitted classification is not valid."""


@dataclass(frozen=True)
class ClassifyResult:
    transaction_id: int
    applied_to: int  # how many transactions were updated (>1 for bulk)
    next_pending_id: int | None
    # True when the chosen mode still needs per-person detail from the user.
    needs_allocation: bool = False
    allocation_mode: str = allocation.PERSONAL


def classify(
    conn: sqlite3.Connection,
    transaction_id: int,
    expense_name: str,
    description: str | None = None,
    category_id: int | None = None,
    new_category_name: str | None = None,
    apply_to_merchant: bool = False,
    allocation_mode: str = allocation.PERSONAL,
) -> ClassifyResult:
    """Record the user's enrichment for a transaction.

    `new_category_name` creates a category on the fly, so the user never has to
    leave the classify screen to add one. `apply_to_merchant` extends the same
    classification to every other pending transaction from the same merchant -
    the shortcut that makes a large backlog tractable.
    """
    expense_name = (expense_name or "").strip()
    if not expense_name:
        raise ClassificationError("Expense name is required.")

    txn = transactions_repo.get(conn, transaction_id)
    if txn is None:
        raise ClassificationError(f"No transaction #{transaction_id}.")
    if txn.direction != "debit":
        raise ClassificationError("Only spending can be classified.")

    if new_category_name and new_category_name.strip():
        category_id = categories_repo.create(conn, new_category_name).id
    elif category_id is not None and categories_repo.get(conn, category_id) is None:
        raise ClassificationError(f"No category #{category_id}.")

    if allocation_mode not in allocation.MODES:
        raise ClassificationError(f"Unknown split mode {allocation_mode!r}.")

    # One split cannot describe many different transactions, so bulk always
    # means "all mine" - the user can re-open any of them to split it.
    if apply_to_merchant:
        allocation_mode = allocation.PERSONAL

    targets = [transaction_id]
    if apply_to_merchant and txn.merchant_normalized:
        targets = merchants_repo.pending_ids_for_merchant(conn, txn.merchant_normalized)
        if transaction_id not in targets:
            targets.append(transaction_id)

    with db.transaction(conn):
        for target in targets:
            transactions_repo.save_classification(
                conn, target, expense_name, (description or "").strip() or None,
                category_id, allocation_mode,
            )
            transactions_repo.set_status(conn, target, CLASSIFIED)
        if category_id is not None:
            categories_repo.bump_use(conn, category_id)
        merchants_repo.record(conn, txn.merchant_normalized, category_id, expense_name)

    # "Just me" needs no further input, so record the full amount against you
    # straight away. Every classified transaction therefore always has a
    # complete allocation, which is what reporting can rely on.
    if allocation_mode == allocation.PERSONAL:
        for target in targets:
            target_txn = transactions_repo.get(conn, target)
            if target_txn:
                allocation.apply(conn, target, allocation.personal(target_txn.amount_minor))

    return ClassifyResult(
        transaction_id=transaction_id,
        applied_to=len(targets),
        next_pending_id=transactions_repo.next_pending_id(conn),
        needs_allocation=allocation_mode != allocation.PERSONAL,
        allocation_mode=allocation_mode,
    )


def skip(conn: sqlite3.Connection, transaction_id: int) -> int | None:
    """Take a transaction out of the queue without classifying it."""
    with db.transaction(conn):
        transactions_repo.set_status(conn, transaction_id, SKIPPED)
    return transactions_repo.next_pending_id(conn)


def undo(conn: sqlite3.Connection, transaction_id: int) -> None:
    """Return a transaction to the queue, discarding its enrichment.

    The bank-reported data is untouched, so this is always safe.
    """
    with db.transaction(conn):
        # Clear the split too. Leaving allocation rows behind would keep
        # showing money as owed to you for an expense that no longer exists.
        allocations_repo.replace_for_transaction(conn, transaction_id, [])
        allocations_repo.replace_items(conn, transaction_id, [])
        transactions_repo.delete_classification(conn, transaction_id)
        transactions_repo.set_status(conn, transaction_id, transactions_repo.PENDING)


def classify_many(
    conn: sqlite3.Connection,
    transaction_ids: list[int],
    expense_name: str,
    category_id: int | None = None,
) -> int:
    """Apply one classification to an explicit set of transactions."""
    expense_name = (expense_name or "").strip()
    if not expense_name:
        raise ClassificationError("Expense name is required.")
    if not transaction_ids:
        return 0

    applied = 0
    targets: list[tuple[int, int]] = []
    with db.transaction(conn):
        for transaction_id in transaction_ids:
            txn = transactions_repo.get(conn, transaction_id)
            if txn is None or txn.direction != "debit":
                continue
            transactions_repo.save_classification(
                conn, transaction_id, expense_name, None, category_id, allocation.PERSONAL
            )
            transactions_repo.set_status(conn, transaction_id, CLASSIFIED)
            merchants_repo.record(conn, txn.merchant_normalized, category_id, expense_name)
            targets.append((transaction_id, txn.amount_minor))
            applied += 1
        if category_id is not None and applied:
            categories_repo.bump_use(conn, category_id)

    for transaction_id, amount_minor in targets:
        allocation.apply(conn, transaction_id, allocation.personal(amount_minor))
    return applied


def queue_summary(conn: sqlite3.Connection) -> dict[str, int]:
    counts = transactions_repo.counts_by_status(conn)
    return {
        "pending": counts.get(transactions_repo.PENDING, (0, 0))[0],
        "pending_total_minor": counts.get(transactions_repo.PENDING, (0, 0))[1],
        "classified": counts.get(CLASSIFIED, (0, 0))[0],
        "classified_total_minor": counts.get(CLASSIFIED, (0, 0))[1],
    }


@dataclass(frozen=True)
class MonthQueue:
    """One month's slice of the classification queue."""

    month: str
    label: str
    is_current: bool
    transactions: list
    count: int
    total_minor: int
    backlog_count: int       # still pending in *earlier* months
    backlog_total_minor: int
    months: list             # [(month, label, count)] with anything pending
    is_archived: bool = False
    archived: list = field(default_factory=list)   # [(month, label)] closed months


def month_queue(
    conn: sqlite3.Connection, month: str, tz_name: str, limit: int = 200
) -> MonthQueue:
    """The queue for one calendar month.

    Scoping by month is what makes the queue self-clearing: on the 1st the
    current month is empty again, with no scheduled job and without destroying
    anything. Earlier months stay reachable so unclassified spending is never
    quietly written off.
    """
    since, until = periods.month_bounds(month, tz_name)
    transactions = transactions_repo.list_pending(conn, limit=limit, since=since, until=until)

    buckets: dict[str, list[int]] = {}
    for occurred_at, amount in transactions_repo.pending_occurrences(conn):
        bucket = buckets.setdefault(periods.month_of(occurred_at, tz_name), [0, 0])
        bucket[0] += 1
        bucket[1] += amount

    # Archived months drop out of the chips and the backlog totals. The month
    # actually being viewed is kept, so one reached by URL can still be read
    # and restored rather than silently reporting itself as empty.
    hidden = months_repo.list_archived(conn)
    buckets = {m: v for m, v in buckets.items() if m not in hidden or m == month}

    current = buckets.get(month, [0, 0])
    backlog = [(m, v) for m, v in buckets.items() if m < month]

    months = sorted(
        {**{m: v for m, v in buckets.items()}, month: current}.items(), reverse=True
    )
    return MonthQueue(
        month=month,
        label=periods.month_label(month),
        is_current=month == periods.current_month(tz_name),
        transactions=transactions,
        count=current[0],
        total_minor=current[1],
        backlog_count=sum(v[0] for _, v in backlog),
        backlog_total_minor=sum(v[1] for _, v in backlog),
        months=[(m, periods.month_label(m), v[0]) for m, v in months],
        is_archived=month in hidden,
        archived=[(m, periods.month_label(m)) for m in hidden],
    )


def recent_classified(conn: sqlite3.Connection, tz_name: str, limit: int = 100) -> list:
    """Classified spending for the history screen, minus archived months.

    Archiving is a month-level decision, so the filter has to happen after the
    rows are grouped into local months - which SQL here cannot do without
    knowing the time zone.
    """
    hidden = months_repo.list_archived(conn)
    rows = transactions_repo.recent_classified(conn, limit=limit)
    if not hidden:
        return rows
    # ponytail: filters after the LIMIT, so an archived month shrinks the page
    # below `limit`. Fine for one person's history; paginate if that stops being true.
    return [(txn, entry) for txn, entry in rows
            if periods.month_of(txn.occurred_at, tz_name) not in hidden]


def next_in_month(
    conn: sqlite3.Connection, month: str, tz_name: str, after_id: int | None = None
) -> int | None:
    since, until = periods.month_bounds(month, tz_name)
    return transactions_repo.next_pending_id(conn, after_id=after_id, since=since, until=until)


def skip_month(conn: sqlite3.Connection, month: str, tz_name: str) -> int:
    """Clear a whole month out of the queue without classifying it.

    For deliberately writing off an old backlog. The transactions stay in the
    database as `ignored`, so the decision is reversible.
    """
    since, until = periods.month_bounds(month, tz_name)
    pending = transactions_repo.list_pending(conn, limit=10_000, since=since, until=until)
    with db.transaction(conn):
        for txn in pending:
            transactions_repo.set_status(conn, txn.id, SKIPPED)
    return len(pending)


def pending_context(conn: sqlite3.Connection, txn: Transaction) -> int:
    """How many pending transactions share this merchant, including this one."""
    return merchants_repo.count_pending_for_merchant(conn, txn.merchant_normalized)
