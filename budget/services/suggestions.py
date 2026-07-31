"""Pre-fill guesses so most transactions become a single tap.

Three sources, strongest first:

1. What you chose last time for this exact merchant (merchant memory).
2. NayaPay's own merchant category, mapped to one of yours.
3. A small seed map of well-known merchants, so the very first classification
   of Foodpanda or Netflix is already correct.

A suggestion is never applied automatically - it only pre-fills the form.
"""

from __future__ import annotations

import sqlite3

from ..models import Category, Suggestion, Transaction
from ..repo import categories as categories_repo
from ..repo import merchants as merchants_repo

# NayaPay's MCC descriptions -> our category names. Matched on substrings,
# lowercased, first hit wins.
MCC_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("grocery", "Groceries"),
    ("supermarket", "Groceries"),
    ("restaurant", "Food"),
    ("eating place", "Food"),
    ("fast food", "Food"),
    ("caterer", "Food"),
    ("bakery", "Food"),
    ("service station", "Fuel"),
    ("fuel", "Fuel"),
    ("petrol", "Fuel"),
    ("taxi", "Transport"),
    ("transportation", "Transport"),
    ("airline", "Travel"),
    ("hotel", "Travel"),
    ("lodging", "Travel"),
    ("drug store", "Healthcare"),
    ("pharmacy", "Healthcare"),
    ("medical", "Healthcare"),
    ("hospital", "Healthcare"),
    ("school", "Education"),
    ("college", "Education"),
    ("book store", "Education"),
    ("telecommunication", "Bills"),
    ("utility", "Bills"),
    ("cable", "Bills"),
    ("insurance", "Bills"),
    ("digital goods", "Subscriptions"),
    ("subscription", "Subscriptions"),
    ("motion picture", "Entertainment"),
    ("game", "Entertainment"),
    ("record store", "Entertainment"),
    ("clothing", "Shopping"),
    ("department store", "Shopping"),
    ("merchandise", "Shopping"),
)

# Seeded from the merchants that actually appear in this mailbox, so the very
# first classification of each is already right.
MERCHANT_SEEDS: tuple[tuple[str, str, str], ...] = (
    # merchant substring, expense name, category
    ("FOODPANDA", "Food delivery", "Food"),
    ("FOOD PANDA", "Food delivery", "Food"),
    ("NETFLIX", "Netflix", "Subscriptions"),
    ("STEAMGAMES", "Steam", "Entertainment"),
    ("AMAZON WEB SERVICES", "AWS", "Bills"),
    ("TELENOR", "Mobile top-up", "Bills"),
    ("JAZZ", "Mobile top-up", "Bills"),
    ("UFONE", "Mobile top-up", "Bills"),
    ("ZONG", "Mobile top-up", "Bills"),
    ("CAREEM", "Ride", "Transport"),
    ("UBER", "Ride", "Transport"),
    ("K ELECTRIC", "Electricity", "Bills"),
    ("CHAI", "Tea", "Food"),
)


def _category_by_name(conn: sqlite3.Connection, name: str) -> Category | None:
    return categories_repo.get_by_name(conn, name)


def for_transaction(conn: sqlite3.Connection, txn: Transaction) -> Suggestion:
    """Best available guess for this transaction."""
    # 1. What the user chose last time for this merchant.
    rule = merchants_repo.get(conn, txn.merchant_normalized)
    if rule and (rule.suggested_name or rule.category_id):
        return Suggestion(
            expense_name=rule.suggested_name,
            category_id=rule.category_id,
            category_name=rule.category_name,
            source="merchant_history",
            confidence=rule.hit_count,
        )

    merchant = (txn.merchant_normalized or "").upper()

    # 2. A known merchant we ship a default for.
    for needle, expense_name, category_name in MERCHANT_SEEDS:
        if needle in merchant:
            category = _category_by_name(conn, category_name)
            return Suggestion(
                expense_name=expense_name,
                category_id=category.id if category else None,
                category_name=category.name if category else category_name,
                source="known_merchant",
                confidence=0,
            )

    # 3. NayaPay's own merchant category description.
    if txn.merchant_category:
        description = txn.merchant_category.lower()
        for needle, category_name in MCC_KEYWORDS:
            if needle in description:
                category = _category_by_name(conn, category_name)
                return Suggestion(
                    expense_name=None,
                    category_id=category.id if category else None,
                    category_name=category.name if category else category_name,
                    source="merchant_category",
                    confidence=0,
                )

    return Suggestion()
