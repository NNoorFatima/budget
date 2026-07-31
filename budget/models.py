"""Domain objects passed between layers.

Repositories return these instead of `sqlite3.Row`, so services and templates
never depend on column names or on SQLite itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Category:
    id: int
    name: str
    is_builtin: bool
    use_count: int = 0


@dataclass(frozen=True)
class Transaction:
    id: int
    direction: str
    amount_minor: int
    currency: str
    occurred_at: datetime
    status: str
    merchant_raw: str | None = None
    merchant_normalized: str | None = None
    merchant_category: str | None = None
    transaction_type: str | None = None
    payment_method: str | None = None
    account_tail: str | None = None
    fee_minor: int | None = None
    external_txn_id: str | None = None
    possible_duplicate_of: int | None = None

    @property
    def display_name(self) -> str:
        return self.merchant_normalized or self.merchant_raw or "Unknown"


@dataclass(frozen=True)
class Classification:
    transaction_id: int
    expense_name: str
    description: str | None
    category_id: int | None
    category_name: str | None
    allocation_mode: str
    classified_at: str


@dataclass(frozen=True)
class Person:
    id: int
    nickname: str
    display_name: str | None = None
    relationship: str | None = None
    is_self: bool = False


@dataclass(frozen=True)
class Allocation:
    """One person's share of one transaction.

    The row where `is_self` is true is what hits your budget. The others are
    receivables - money you fronted and expect back.
    """

    person_id: int
    nickname: str
    amount_minor: int
    is_self: bool = False
    settlement_status: str = "outstanding"

    @property
    def is_settled(self) -> bool:
        return self.settlement_status in {"settled", "n/a"}


@dataclass(frozen=True)
class ItemLine:
    """A line item from an itemised bill, and who shared it."""

    name: str
    amount_minor: int
    participants: tuple[str, ...] = ()

    @property
    def per_person_minor(self) -> int:
        """Indicative only - the exact split uses largest-remainder rounding."""
        return self.amount_minor // max(len(self.participants), 1)


@dataclass(frozen=True)
class Suggestion:
    """A pre-filled guess for a transaction, with why it was offered."""

    expense_name: str | None = None
    category_id: int | None = None
    category_name: str | None = None
    source: str | None = None  # merchant_history | merchant_category | None
    confidence: int = 0        # how many past classifications back it

    @property
    def is_useful(self) -> bool:
        return bool(self.expense_name or self.category_id)
