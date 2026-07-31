"""Turn a NayaPay notification email into a structured transaction.

Calibrated against ~500 real NayaPay emails. What that data showed:

* **The subject is the only reliable source across every template.** Bodies
  vary enormously - a card receipt is a 33 KB label/value table, while a P2P
  credit collapses to one unlabelled line ("287 FATIMA NISAR 6a42... 29 Jun
  2026, 01:11 PM fatimanisar411"). Every subject, by contrast, follows a small
  fixed set of shapes. So the subject drives kind, direction and amount, and
  the body enriches with transaction id, fee, card, and merchant category.

* **Direction is never spelled out.** No "debited"/"credited" wording exists.
  It comes from the subject verb (sent/got/spent/topped up), the signed header
  figure ("- Rs. 1,499"), and the "Amount Paid" vs "Amount Received" label.

* **Every email carries a security footer** reading "...will never ask you for
  your password, MPIN, OTP or debit card PIN". Left in place it makes every
  single email look like an OTP notification, so it is stripped first.

* **Bodies are label/value tables split across lines**, not "Label: value".
  A generic `^merchant` rule reads "Merchant Category" and returns the string
  "Category", so labels are matched exactly against the following line.

* **Failed and reversed transactions exist and must not be booked.** A failure
  notice and a success notice can both arrive for the same amount minutes
  apart, and a reversal names the original via "Reference Transaction ID".

Anything that cannot be parsed is quarantined with a reason, never guessed at
and never dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from html import unescape
from html.parser import HTMLParser

from .money import parse_minor
from .timeutil import zone

# --------------------------------------------------------------------------
# Email body -> plain text
# --------------------------------------------------------------------------

_SKIP_TAGS = {"script", "style", "head", "title"}
_BREAK_TAGS = {"br", "p", "div", "tr", "td", "th", "li", "table", "h1", "h2", "h3"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _BREAK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif tag in _BREAK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        extractor.close()
    except Exception:  # malformed HTML: keep whatever was parsed so far
        pass
    return unescape("".join(extractor.parts))


def normalize_text(text: str) -> str:
    """Collapse whitespace and drop blank lines, preserving line structure.

    NayaPay's HTML yields hundreds of blank lines between cells; dropping them
    puts each label directly above its value, which is what the label/value
    extraction below relies on.
    """
    text = text.replace("\xa0", " ").replace("​", "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


# Boilerplate that appears on every email. It mentions OTPs and debit card
# PINs, so it must be removed before any keyword classification runs.
_FOOTER_MARKERS = (
    "Do not reply to this email",
    "NayaPay (Private) Limited is authorised",
    "will never ask you for your password",
)


def strip_footer(text: str) -> str:
    cut = min((i for i in (text.find(m) for m in _FOOTER_MARKERS) if i >= 0), default=-1)
    return text[:cut].rstrip() if cut > 0 else text


_EMOJI = re.compile(
    "["
    "\U0001F000-\U0001FAFF"  # emoticons, pictographs, transport, symbols
    "←-⇿"          # arrows
    "⌀-⏿"          # misc technical
    "☀-➿"          # misc symbols and dingbats
    "⬀-⯿"          # misc symbols and arrows
    "️‍"           # variation selector-16, zero-width joiner
    "]"
)


def clean_subject(subject: str) -> str:
    """Strip the trailing emoji NayaPay decorates every subject with."""
    return re.sub(r"\s+", " ", _EMOJI.sub("", subject)).strip()


# --------------------------------------------------------------------------
# Shared fragments
# --------------------------------------------------------------------------

_NUM = r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)"
_AMT = r"(?P<amount>[0-9][0-9,]*(?:\.[0-9]{1,2})?)"
_CUR = r"(?:rs\.?|pkr|₨)"
_AMOUNT_ANY = re.compile(rf"(?:{_CUR}\s*{_NUM}|{_NUM}\s*{_CUR})", re.I)
# Mask glyphs seen in account/card numbers. NayaPay uses U+25CF.
_MASK = r"[*x•●·]"

Pattern = tuple[str, re.Pattern[str]]


def _rules(*pairs: tuple[str, str]) -> list[Pattern]:
    return [(name, re.compile(rx, re.I | re.M)) for name, rx in pairs]


# --------------------------------------------------------------------------
# Subject parsing - the primary signal
# --------------------------------------------------------------------------

# kind: transaction | reversal | failed | notice
# Order matters: failure and reversal notices are recognised before the
# success shapes, so a "...failed" subject can never be booked as a spend.
SUBJECT_RULES: list[tuple[str, re.Pattern[str], str, str | None]] = [
    ("failed_online", re.compile(rf"^an? .*transaction of {_CUR}\s*{_AMT}.* failed", re.I), "failed", None),
    ("failed_generic", re.compile(r"\bfailed\b", re.I), "failed", None),
    ("reversal_amount", re.compile(rf"^transaction of {_CUR}\s*{_AMT} reversed", re.I), "reversal", "credit"),
    ("reversal_generic", re.compile(r"\breversed\b", re.I), "reversal", "credit"),
    ("sent", re.compile(rf"^you sent {_CUR}\s*{_AMT} to (?P<party>.+)$", re.I), "transaction", "debit"),
    ("got", re.compile(rf"^you got {_CUR}\s*{_AMT} from (?P<party>.+)$", re.I), "transaction", "credit"),
    ("spent", re.compile(rf"^you spent {_CUR}\s*{_AMT} at (?P<party>.+)$", re.I), "transaction", "debit"),
    ("mobile_topup", re.compile(rf"^you topped up your mobile balance with {_CUR}\s*{_AMT}", re.I), "transaction", "debit"),
    ("postpaid_bill", re.compile(rf"^you paid your .*?bill of {_CUR}\s*{_AMT}", re.I), "transaction", "debit"),
    ("mobile_bundle", re.compile(rf"^you subscribed to a .*?bundle of {_CUR}\s*{_AMT}", re.I), "transaction", "debit"),
]

_OTP_SUBJECT = re.compile(r"\botp\b|one[- ]time password|verification code", re.I)
_STATEMENT_SUBJECT = re.compile(r"\bstatement\b", re.I)
_PROMO_SUBJECT = re.compile(r"exclusive offer|limited time|introducing|"
                            r"newsletter|\bwin a\b|promo code|sale is live", re.I)


@dataclass(frozen=True)
class SubjectInfo:
    kind: str
    rule: str
    direction: str | None = None
    amount_minor: int | None = None
    party: str | None = None


def parse_subject(subject: str) -> SubjectInfo | None:
    """Read kind, direction, amount and counterparty out of the subject line."""
    text = clean_subject(subject)
    if not text:
        return None
    if _OTP_SUBJECT.search(text):
        return SubjectInfo("otp", "otp_subject")
    if _STATEMENT_SUBJECT.search(text):
        return SubjectInfo("statement", "statement_subject")
    if _PROMO_SUBJECT.search(text):
        return SubjectInfo("promo", "promo_subject")

    for name, regex, kind, direction in SUBJECT_RULES:
        match = regex.search(text)
        if not match:
            continue
        groups = match.groupdict()
        amount = None
        if groups.get("amount"):
            try:
                amount = parse_minor(groups["amount"])
            except ValueError:
                amount = None
        party = (groups.get("party") or "").strip() or None
        return SubjectInfo(kind, name, direction, amount, party)
    return None


# --------------------------------------------------------------------------
# Body label/value extraction
# --------------------------------------------------------------------------


def _label_key(text: str) -> str:
    """'Service Fee (Incl. Tax)' -> 'servicefeeincltax'."""
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def extract_fields(text: str) -> dict[str, str]:
    """Build a label -> value map from the receipt's table.

    Handles both layouts NayaPay uses: "Label: value" on one line, and a label
    line immediately followed by its value line. Matching whole labels rather
    than prefixes is what keeps "Merchant Category" from being mistaken for
    "Merchant Details".
    """
    lines = text.split("\n")
    fields: dict[str, str] = {}
    for index, line in enumerate(lines):
        if ":" in line:
            label, _, value = line.partition(":")
            if value.strip() and len(label) <= 48:
                fields.setdefault(_label_key(label), value.strip())
                continue
        if len(line) <= 48 and index + 1 < len(lines):
            fields.setdefault(_label_key(line), lines[index + 1].strip())
    fields.pop("", None)
    return fields


def _field(fields: dict[str, str], *keys: str) -> tuple[str, str] | None:
    for key in keys:
        value = fields.get(key)
        if value and value not in {"-", "N/A"}:
            return value, key
    return None


def _fee_field(fields: dict[str, str]) -> tuple[str, str] | None:
    for key, value in fields.items():
        if key.startswith("servicefee") or key in {"fee", "charges", "bankcharges"}:
            if value and value != "-":
                return value, key
    return None


# --------------------------------------------------------------------------
# Header block
# --------------------------------------------------------------------------

# Every receipt has the same four-line header: counterparty, transaction type,
# timestamp, signed amount. Anchoring on the timestamp recovers the other two
# even for templates (mobile top-up) that carry no labelled counterparty.
_BARE_DATETIME = re.compile(
    r"^(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4}"
    r"(?:\s*,?\s*\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]\.?M\.?)?)?)\s*$", re.I)


@dataclass(frozen=True)
class HeaderBlock:
    counterparty: str | None = None
    transaction_type: str | None = None
    datetime_text: str | None = None


def parse_header_block(text: str) -> HeaderBlock:
    lines = text.split("\n")
    for index, line in enumerate(lines):
        match = _BARE_DATETIME.match(line)
        if not match:
            continue
        party = lines[index - 2].strip() if index >= 2 else None
        kind = lines[index - 1].strip() if index >= 1 else None
        # Guard against prose immediately above the timestamp.
        if party and (len(party) > 60 or party.endswith((".", "!", "?"))):
            party = None
        if kind and (len(kind) > 60 or kind.endswith((".", "!", "?"))):
            kind = None
        return HeaderBlock(party, kind, match.group(1))
    return HeaderBlock()


# --------------------------------------------------------------------------
# Fallback regex rules (templates without a recognisable table)
# --------------------------------------------------------------------------

AMOUNT_RULES: list[Pattern] = _rules(
    ("total_amount", rf"^(?:grand\s+|net\s+)?total(?:\s+amount)?\b[^\n:]{{0,16}}:?\s*{_CUR}?\s*{_NUM}"),
    ("amount_label", rf"^amount\s+(?:sent|paid|received|debited|credited|transferred)\b[^\n:]{{0,16}}:?\s*{_CUR}?\s*{_NUM}"),
    ("labelled_amount", rf"^(?:transaction\s+)?amount\b[^\n:]{{0,24}}:?\s*{_CUR}?\s*{_NUM}"),
    ("currency_prefixed", rf"{_CUR}\s*{_NUM}"),
    ("currency_suffixed", rf"{_NUM}\s*{_CUR}\b"),
)

# The last two grab any currency-looking number - a guess, not an extraction.
# Ambiguous guesses are quarantined rather than booked with a wrong figure.
GENERIC_AMOUNT_RULES = {"currency_prefixed", "currency_suffixed"}

DATETIME_RULES: list[Pattern] = _rules(
    ("labelled_datetime", r"^date\s*(?:&|and)?\s*time\s*:?\s*(.+)"),
    ("transaction_date", r"^transaction\s+date(?:\s*(?:&|and)?\s*time)?\s*:?\s*(.+)"),
    ("inline_datetime", r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\s*,?\s*\d{1,2}:\d{2}(?:\s*[AP]\.?M\.?)?)"),
    ("labelled_date", r"^date\s*:?\s*(.+)"),
)

ACCOUNT_TAIL_RULES: list[Pattern] = _rules(
    ("masked_digits", rf"{_MASK}{{2,}}\s*(\d{{4}})\b"),
    ("ending_in", r"\bending (?:in|with)\s*(\d{4})\b"),
    ("card_suffix", r"\b(?:virtual|physical|card)[- ](\d{4})\b"),
)

# Signed header figure, e.g. "- Rs. 1,499". The lookbehind stops it firing
# inside a numeric range or a hyphenated bank name.
_SIGNED_DEBIT_AMOUNT = re.compile(rf"(?<![\d.,])[-−–]\s*{_CUR}\s*{_NUM}", re.I)
_SIGNED_CREDIT_AMOUNT = re.compile(rf"(?<![\d.,])\+\s*{_CUR}\s*{_NUM}", re.I)
_PAID_LABEL = re.compile(r"^amount\s+(?:sent|paid|debited|transferred)\b", re.I | re.M)
_RECEIVED_LABEL = re.compile(r"^amount\s+(?:received|credited)\b", re.I | re.M)

DEBIT_HINTS = ("debited", "deducted", "charged", "spent", "paid to", "payment of",
               "purchase at", "withdrawal", "withdrawn", "sent to", "transferred to")
CREDIT_HINTS = ("credited", "received from", "you have received", "deposit",
                "refund", "cashback", "added to your")


def detect_direction(text: str) -> str | None:
    """debit / credit from the body alone, or None when genuinely ambiguous.

    Ambiguity is never resolved by guessing: a credit booked as an expense
    silently corrupts the budget, so those emails go to quarantine instead.
    """
    if _SIGNED_DEBIT_AMOUNT.search(text):
        return "debit"
    if _SIGNED_CREDIT_AMOUNT.search(text):
        return "credit"
    if _PAID_LABEL.search(text):
        return "debit"
    if _RECEIVED_LABEL.search(text):
        return "credit"

    lowered = text.lower()
    debit_at = min((lowered.find(h) for h in DEBIT_HINTS if h in lowered), default=-1)
    credit_at = min((lowered.find(h) for h in CREDIT_HINTS if h in lowered), default=-1)
    if debit_at < 0 and credit_at < 0:
        return None
    if credit_at < 0:
        return "debit"
    if debit_at < 0:
        return "credit"
    return "debit" if debit_at < credit_at else "credit"


# --------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------


def classify_kind(subject: str, body: str) -> str:
    """transaction | reversal | failed | otp | statement | promo | unknown.

    The subject decides whenever it matches a known shape. Only unrecognised
    subjects fall through to inspecting the body.
    """
    info = parse_subject(subject)
    if info is not None:
        return info.kind

    text = strip_footer(normalize_text(body))
    if _AMOUNT_ANY.search(text) and detect_direction(text):
        return "transaction"
    return "unknown"


# --------------------------------------------------------------------------
# Merchant normalization
# --------------------------------------------------------------------------

_NOISE_TOKENS = {
    "PVT", "PVTLTD", "LTD", "LIMITED", "PRIVATE", "LLC", "INC", "CO",
    "PK", "PAK", "PAKISTAN", "PAKISTA", "POS", "ECOM", "ECOMM", "VISA", "MASTERCARD",
    "KARACHI", "LAHORE", "ISLAMABAD", "RAWALPINDI", "PESHAWAR", "MULTAN",
    "LHR", "KHI", "ISB", "RWP", "LHE", "FSD", "MUX", "PEW", "GUJ",
}


def normalize_merchant(raw: str | None) -> str | None:
    """'Foodpanda Karachi Pakista000000000' -> 'FOODPANDA'.

    Stored alongside merchant_raw rather than replacing it: Phase 6 merchant
    learning needs a stable key, while auditing needs the untouched original.
    """
    if not raw:
        return None
    text = re.sub(r"[^A-Za-z0-9]+", " ", raw.upper())
    # Acquirer strings pad names with reference digits ("PAKISTA000000000").
    tokens = [re.sub(r"\d{3,}$", "", t) for t in text.split()]
    tokens = [t for t in tokens if t]
    while tokens and (tokens[-1] in _NOISE_TOKENS or re.fullmatch(r"\d{3,}", tokens[-1])):
        tokens.pop()
    tokens = [t for t in tokens if t not in _NOISE_TOKENS]
    return " ".join(tokens) or None


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


class ParseError(ValueError):
    """Raised when a required field cannot be extracted. Triggers quarantine."""


@dataclass(frozen=True)
class ParsedTransaction:
    direction: str
    amount_minor: int
    currency: str
    occurred_at_utc: datetime
    kind: str = "transaction"
    merchant_raw: str | None = None
    merchant_normalized: str | None = None
    merchant_category: str | None = None
    transaction_type: str | None = None
    external_txn_id: str | None = None
    reverses_external_id: str | None = None
    payment_method: str | None = None
    account_tail: str | None = None
    balance_after_minor: int | None = None
    fee_minor: int | None = None
    # Which pattern or label produced each field. Invaluable when a template
    # changes: `matched_rules` tells you exactly what to fix.
    matched_rules: dict[str, str] = field(default_factory=dict)


def _first_match(rules: list[Pattern], text: str) -> tuple[str, str] | None:
    for name, regex in rules:
        for match in regex.finditer(text):
            for group in match.groups():
                if group and group.strip():
                    return group.strip(), name
    return None


def _distinct_amounts(text: str) -> set[int]:
    found: set[int] = set()
    for match in _AMOUNT_ANY.finditer(text):
        raw = match.group(1) or match.group(2)
        try:
            found.add(parse_minor(raw))
        except ValueError:
            continue
    return found


_DATE_FORMATS = (
    "%d %b %Y, %I:%M %p", "%d %B %Y, %I:%M %p", "%d %b %Y, %H:%M", "%d %B %Y, %H:%M",
    "%d %b %Y %I:%M %p", "%d %B %Y %I:%M %p", "%d %b %Y %H:%M:%S", "%d %b %Y %H:%M",
    "%d %B %Y %H:%M:%S", "%d %B %Y %H:%M", "%d %b %Y", "%d %B %Y",
    # Day-first: the Pakistani convention, so 03/04/2025 is 3 April.
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %I:%M %p", "%d/%m/%Y",
    "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d-%m-%Y %I:%M %p", "%d-%m-%Y",
    "%b %d, %Y %I:%M %p", "%b %d, %Y %H:%M", "%b %d, %Y",
    "%B %d, %Y %I:%M %p", "%B %d, %Y %H:%M", "%B %d, %Y",
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
)


def _parse_datetime(raw: str, tz) -> datetime | None:
    candidate = raw.strip().rstrip(".,;").rstrip(" -–—")
    candidate = re.split(r"\s{2,}|\|", candidate)[0].strip()
    candidate = re.sub(r"\s*\((?:PKT|UTC|GMT)[^)]*\)", "", candidate, flags=re.I).strip()
    candidate = re.sub(r"(?i)\b([AP])\.M\.?\b", r"\1M", candidate)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(candidate, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def parse_transaction(
    subject: str,
    body: str,
    *,
    fallback_dt: datetime,
    timezone_name: str = "Asia/Karachi",
    default_currency: str = "PKR",
) -> ParsedTransaction:
    """Extract a transaction, or raise ParseError naming what could not be read.

    `fallback_dt` (the Gmail delivery time, UTC) is used only when the body
    carries no timestamp: the in-body time is the real transaction time, while
    delivery time is merely close to it.
    """
    tz = zone(timezone_name)
    text = strip_footer(normalize_text(f"{clean_subject(subject)}\n{body}"))
    info = parse_subject(subject)
    fields = extract_fields(text)
    header = parse_header_block(text)
    rules_used: dict[str, str] = {}

    kind = info.kind if info else "transaction"
    if kind in {"failed", "otp", "statement", "promo"}:
        raise ParseError(f"not a bookable transaction (kind={kind})")

    # ---- direction -------------------------------------------------------
    direction = info.direction if info and info.direction else None
    if direction:
        rules_used["direction"] = f"subject:{info.rule}"
    else:
        direction = detect_direction(text)
        rules_used["direction"] = "body"
    if direction is None:
        raise ParseError("could not determine direction (no subject verb, "
                         "signed amount, or paid/received label)")

    # ---- amount ----------------------------------------------------------
    # "Total Amount" is authoritative: it is what left the account, fee
    # included. The subject figure excludes any fee, so it is only a fallback.
    amount_minor = None
    if (found := _field(fields, "totalamount")) is not None:
        try:
            amount_minor = parse_minor(re.sub(rf"^{_CUR}\s*", "", found[0], flags=re.I))
            rules_used["amount"] = "field:totalamount"
        except ValueError:
            amount_minor = None
    if amount_minor is None and (found := _field(fields, "amountpaid", "amountsent",
                                                 "amountreceived")) is not None:
        try:
            amount_minor = parse_minor(re.sub(rf"^{_CUR}\s*", "", found[0], flags=re.I))
            rules_used["amount"] = f"field:{found[1]}"
        except ValueError:
            amount_minor = None
    if amount_minor is None and info and info.amount_minor:
        amount_minor = info.amount_minor
        rules_used["amount"] = f"subject:{info.rule}"
    if amount_minor is None:
        found = _first_match(AMOUNT_RULES, text)
        if found is None:
            raise ParseError("no amount found")
        try:
            amount_minor = parse_minor(found[0])
        except ValueError as exc:
            raise ParseError(f"unparseable amount {found[0]!r}: {exc}") from exc
        if found[1] in GENERIC_AMOUNT_RULES:
            candidates = _distinct_amounts(text)
            if len(candidates) > 1:
                shown = ", ".join(f"{c / 100:g}" for c in sorted(candidates)[:5])
                raise ParseError(f"ambiguous amount: {len(candidates)} figures in the "
                                 f"email and no labelled amount field ({shown})")
        rules_used["amount"] = found[1]
    if amount_minor <= 0:
        raise ParseError(f"non-positive amount ({amount_minor} paisa)")

    currency_match = re.search(r"\b(USD|EUR|GBP|AED|SAR)\b", text)
    currency = currency_match.group(1) if currency_match else default_currency

    # ---- fee -------------------------------------------------------------
    fee_minor = None
    if (found := _fee_field(fields)) is not None:
        try:
            fee_minor = parse_minor(re.sub(rf"^{_CUR}\s*", "", found[0], flags=re.I))
            rules_used["fee"] = f"field:{found[1]}"
        except ValueError:
            fee_minor = None

    # ---- timestamp -------------------------------------------------------
    occurred_at = None
    if header.datetime_text:
        occurred_at = _parse_datetime(header.datetime_text, tz)
        if occurred_at:
            rules_used["occurred_at"] = "header_block"
    if occurred_at is None and (found := _first_match(DATETIME_RULES, text)) is not None:
        occurred_at = _parse_datetime(found[0], tz)
        if occurred_at:
            rules_used["occurred_at"] = found[1]
    if occurred_at is None:
        occurred_at = fallback_dt
        rules_used["occurred_at"] = "gmail_delivery_time"

    # ---- counterparty ----------------------------------------------------
    # Whose name to record depends on which way the money moved. On a reversal
    # the roles are already swapped in the email, so the same rule holds.
    directional = ("destinationacctitle",) if direction == "debit" else ("sourceacctitle",)
    merchant_raw = None
    if (found := _field(fields, "merchantdetails", *directional)) is not None:
        merchant_raw, rule = found
        rules_used["merchant"] = f"field:{rule}"
    elif info and info.party:
        merchant_raw = info.party
        rules_used["merchant"] = f"subject:{info.rule}"
    elif header.counterparty:
        merchant_raw = header.counterparty
        rules_used["merchant"] = "header_block"

    # ---- identifiers -----------------------------------------------------
    external_txn_id = None
    reverses_external_id = None
    if kind == "reversal":
        # A reversal has two ids. Using the reference id as this row's own id
        # would collide with the original and get the reversal dropped as a
        # duplicate, so they are kept apart.
        if (found := _field(fields, "reversaltransactionid", "transactionid")) is not None:
            external_txn_id, rule = found
            rules_used["external_txn_id"] = f"field:{rule}"
        if (found := _field(fields, "referencetransactionid")) is not None:
            reverses_external_id = found[0]
            rules_used["reverses"] = f"field:{found[1]}"
    elif (found := _field(fields, "transactionid")) is not None:
        external_txn_id, rule = found
        rules_used["external_txn_id"] = f"field:{rule}"

    # ---- payment method, card, category ----------------------------------
    method = None
    if (found := _field(fields, "card")) is not None:
        # e.g. "Visa ●●●●7999" -> brand "Visa", tail 7999.
        brand = re.sub(rf"{_MASK}+\s*\d*", "", found[0]).strip(" -")
        method = brand or "Card"
        rules_used["payment_method"] = "field:card"
    elif (found := _field(fields, "channel")) is not None:
        method, rules_used["payment_method"] = found[0], "field:channel"
    elif header.transaction_type and header.transaction_type.lower() in {
            "mobile top-up", "online transaction", "reversal"}:
        method = header.transaction_type
        rules_used["payment_method"] = "header_block"

    tail = None
    if (found := _field(fields, "card")) is not None:
        if match := re.search(rf"{_MASK}*\s*(\d{{4}})\s*$", found[0]):
            tail, rules_used["account_tail"] = match.group(1), "field:card"
    if tail is None and (found := _first_match(ACCOUNT_TAIL_RULES, text)) is not None:
        tail, rules_used["account_tail"] = found

    merchant_category = None
    if (found := _field(fields, "merchantcategory")) is not None:
        merchant_category = found[0]
        rules_used["merchant_category"] = "field:merchantcategory"

    transaction_type = header.transaction_type
    if (found := _field(fields, "typeoftransaction")) is not None and not transaction_type:
        transaction_type = found[0]

    return ParsedTransaction(
        direction=direction,
        amount_minor=amount_minor,
        currency=currency,
        occurred_at_utc=occurred_at,
        kind=kind,
        merchant_raw=merchant_raw[:200] if merchant_raw else None,
        merchant_normalized=normalize_merchant(merchant_raw),
        merchant_category=merchant_category,
        transaction_type=transaction_type[:60] if transaction_type else None,
        external_txn_id=external_txn_id,
        reverses_external_id=reverses_external_id,
        payment_method=method[:60] if method else None,
        account_tail=tail,
        fee_minor=fee_minor,
        matched_rules=rules_used,
    )
