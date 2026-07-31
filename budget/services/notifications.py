"""Deciding what to notify about, separate from how it is delivered."""

from __future__ import annotations

from ..models import Transaction
from ..money import format_minor
from ..notify import Notifier

# Above this many new transactions in one poll, send a single summary instead.
# A first sync can find hundreds; that must not become hundreds of buzzes.
MAX_INDIVIDUAL = 3


def announce(notifier: Notifier, base_url: str, pending: list[Transaction]) -> int:
    """Notify about newly detected spending. Returns messages sent."""
    if not pending:
        return 0

    if len(pending) > MAX_INDIVIDUAL:
        total = sum(t.amount_minor for t in pending)
        sent = notifier.send(
            title=f"{len(pending)} new transactions",
            body=f"{format_minor(total)} waiting to be classified",
            url=f"{base_url}/queue",
        )
        return 1 if sent else 0

    count = 0
    for txn in pending:
        body = f"{txn.display_name}"
        if txn.transaction_type:
            body += f" - {txn.transaction_type}"
        if notifier.send(
            title=f"{format_minor(txn.amount_minor, txn.currency)} spent",
            body=body,
            url=f"{base_url}/classify/{txn.id}",
        ):
            count += 1
    return count
