"""Money is stored as integer minor units (paisa) everywhere.

Floats are never used for amounts. Splitting uses a largest-remainder rule so
the parts always sum back to the original - Rs. 1000 across 3 people becomes
333.34 / 333.33 / 333.33, not 333.33 x 3 = 999.99.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CURRENCY_SYMBOLS = {"PKR": "Rs."}


def parse_minor(text: str) -> int:
    """'1,200.50' -> 120050. Raises ValueError on anything unparseable."""
    cleaned = text.strip().replace(",", "").replace(" ", "")
    if not cleaned:
        raise ValueError("empty amount")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {text!r}") from exc
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_minor(minor: int, currency: str = "PKR") -> str:
    """120050 -> 'Rs. 1,200.50'."""
    symbol = CURRENCY_SYMBOLS.get(currency, currency)
    sign = "-" if minor < 0 else ""
    whole, frac = divmod(abs(minor), 100)
    return f"{sign}{symbol} {whole:,}.{frac:02d}"


def split_evenly(total_minor: int, parts: int, remainder_to_first: bool = True) -> list[int]:
    """Split into `parts` amounts that sum exactly to `total_minor`.

    The leftover paisa go to the first share (you, by convention) rather than
    being dropped, so validation against the transaction total always passes.
    """
    if parts < 1:
        raise ValueError("parts must be >= 1")
    base, remainder = divmod(total_minor, parts)
    shares = [base] * parts
    for i in range(remainder):
        shares[i if remainder_to_first else -(i + 1)] += 1
    return shares
