-- Budget ledger schema.
--
-- Design rule: immutable bank-reported facts (emails, transactions) are kept
-- strictly separate from user-supplied enrichment (classifications,
-- allocations). Re-classifying an expense never touches what the bank said.
--
-- All timestamps are UTC ISO-8601 strings. All money is INTEGER minor units.

PRAGMA foreign_keys = ON;


-- ---------------------------------------------------------------- Phase 1 --
-- Raw email audit trail. Every NayaPay mail we fetch lands here exactly once,
-- including ones we could not parse, so nothing is ever silently dropped.
CREATE TABLE IF NOT EXISTS emails (
    id                INTEGER PRIMARY KEY,
    gmail_message_id  TEXT    NOT NULL UNIQUE,
    gmail_thread_id   TEXT,
    from_addr         TEXT,
    subject           TEXT,
    internal_date_ms  INTEGER NOT NULL,
    received_at_utc   TEXT    NOT NULL,
    body_text         TEXT    NOT NULL,
    kind              TEXT    NOT NULL,   -- transaction | otp | statement | promo | unknown
    parse_status      TEXT    NOT NULL,   -- parsed | quarantined | ignored | duplicate
    parse_error       TEXT,
    fetched_at_utc    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_emails_status ON emails (parse_status);
CREATE INDEX IF NOT EXISTS ix_emails_date   ON emails (internal_date_ms DESC);


-- What the bank told us. Never edited by classification.
CREATE TABLE IF NOT EXISTS transactions (
    id                    INTEGER PRIMARY KEY,
    email_id              INTEGER NOT NULL REFERENCES emails (id) ON DELETE CASCADE,
    external_txn_id       TEXT,
    direction             TEXT    NOT NULL CHECK (direction IN ('debit', 'credit')),
    merchant_raw          TEXT,
    merchant_normalized   TEXT,
    -- NayaPay's own MCC description, e.g. "Miscellaneous General Merchandise".
    -- A head start for Phase 6 category suggestion.
    merchant_category     TEXT,
    -- "Online Transaction", "Mobile Top-Up", "Reversal", or the counterparty
    -- bank for a transfer. Taken from the receipt header.
    transaction_type      TEXT,
    -- The figure that actually left the account ("Total Amount"), fee included.
    amount_minor          INTEGER NOT NULL CHECK (amount_minor > 0),
    -- The service-fee component of it, when the receipt breaks it out.
    fee_minor             INTEGER,
    currency              TEXT    NOT NULL DEFAULT 'PKR',
    occurred_at_utc       TEXT    NOT NULL,
    payment_method        TEXT,
    account_tail          TEXT,
    balance_after_minor   INTEGER,
    -- pending_classification | classified | ignored | credit_received
    -- | reversal (this row undoes another) | reversed (this row was undone)
    status                TEXT    NOT NULL DEFAULT 'pending_classification',
    -- Set on a reversal row, pointing at the transaction it cancels. A failed
    -- transfer that NayaPay refunds must not be counted as spending, so the
    -- original is moved to status 'reversed' and drops out of the budget.
    reverses_transaction_id INTEGER REFERENCES transactions (id),
    -- The bank's id for the cancelled transaction, kept even when that row is
    -- not present yet. Gmail returns newest-first, so a reversal is routinely
    -- seen before its original; this lets the link be made from either side.
    reverses_external_id  TEXT,
    -- Soft flag from the fuzzy merchant+amount+time check. Never blocks
    -- ingestion: two coffees at the same shop a minute apart are both real.
    possible_duplicate_of INTEGER REFERENCES transactions (id),
    created_at_utc        TEXT    NOT NULL,
    updated_at_utc        TEXT    NOT NULL
);

-- One email describes at most one transaction.
CREATE UNIQUE INDEX IF NOT EXISTS ux_txn_email ON transactions (email_id);
-- The bank's own reference is a hard dedupe key when present.
CREATE UNIQUE INDEX IF NOT EXISTS ux_txn_external
    ON transactions (external_txn_id) WHERE external_txn_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_txn_status   ON transactions (status);
CREATE INDEX IF NOT EXISTS ix_txn_occurred ON transactions (occurred_at_utc DESC);
CREATE INDEX IF NOT EXISTS ix_txn_merchant ON transactions (merchant_normalized);


-- Incremental sync bookmarks (last seen internalDate, etc).
CREATE TABLE IF NOT EXISTS sync_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);


-- -------------------------------------------------------------- Phase 2-3 --
CREATE TABLE IF NOT EXISTS categories (
    id             INTEGER PRIMARY KEY,
    name           TEXT    NOT NULL UNIQUE,
    is_builtin     INTEGER NOT NULL DEFAULT 0,
    is_archived    INTEGER NOT NULL DEFAULT 0,
    use_count      INTEGER NOT NULL DEFAULT 0,
    created_at_utc TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS people (
    id             INTEGER PRIMARY KEY,
    nickname       TEXT    NOT NULL UNIQUE,
    display_name   TEXT,
    relationship   TEXT,
    is_self        INTEGER NOT NULL DEFAULT 0,
    created_at_utc TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- User enrichment: the part the bank cannot know.
CREATE TABLE IF NOT EXISTS classifications (
    id              INTEGER PRIMARY KEY,
    transaction_id  INTEGER NOT NULL UNIQUE REFERENCES transactions (id) ON DELETE CASCADE,
    expense_name    TEXT    NOT NULL,
    description     TEXT,
    category_id     INTEGER REFERENCES categories (id),
    -- personal | equal_split | unequal_split | itemized
    allocation_mode TEXT    NOT NULL,
    classified_at   TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Who owes what. The row where person.is_self = 1 is your budget impact; the
-- rest are receivables. Sum(amount_minor) must equal the transaction amount.
CREATE TABLE IF NOT EXISTS allocations (
    id                INTEGER PRIMARY KEY,
    transaction_id    INTEGER NOT NULL REFERENCES transactions (id) ON DELETE CASCADE,
    person_id         INTEGER NOT NULL REFERENCES people (id),
    amount_minor      INTEGER NOT NULL,
    -- n/a (your own share) | outstanding | settled
    settlement_status TEXT    NOT NULL DEFAULT 'outstanding',
    settled_at_utc    TEXT,
    UNIQUE (transaction_id, person_id)
);

-- Line items for allocation_mode = 'itemized'.
CREATE TABLE IF NOT EXISTS items (
    id             INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions (id) ON DELETE CASCADE,
    name           TEXT    NOT NULL,
    amount_minor   INTEGER NOT NULL CHECK (amount_minor > 0)
);

CREATE TABLE IF NOT EXISTS item_participants (
    item_id   INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people (id),
    PRIMARY KEY (item_id, person_id)
);


-- ---------------------------------------------------------------- Phase 6 --
-- Learned merchant -> suggestion mapping, built from past classifications.
CREATE TABLE IF NOT EXISTS merchant_rules (
    merchant_normalized TEXT PRIMARY KEY,
    category_id         INTEGER REFERENCES categories (id),
    suggested_name      TEXT,
    hit_count           INTEGER NOT NULL DEFAULT 1,
    last_used_utc       TEXT    NOT NULL DEFAULT (datetime('now'))
);


-- ---------------------------------------------------------------- Phase 7 --
CREATE TABLE IF NOT EXISTS budgets (
    id           INTEGER PRIMARY KEY,
    category_id  INTEGER NOT NULL REFERENCES categories (id),
    year         INTEGER NOT NULL,
    month        INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
    UNIQUE (category_id, year, month)
);


-- -------------------------------------------------------------- Archiving --
-- Months the user has closed. Deliberately month-level rather than a flag on
-- each transaction: one row hides a whole month, restoring is a single delete,
-- and no transaction row is ever touched - so archiving cannot lose anything
-- the bank reported. Mail that arrives later into an archived month is hidden
-- automatically, which a per-transaction flag would not manage.
--
-- Distinct from a write-off: that marks transactions `ignored` because they
-- will never be classified. This says "stop showing me this month at all".
CREATE TABLE IF NOT EXISTS archived_months (
    month       TEXT PRIMARY KEY CHECK (month LIKE '____-__'),
    archived_at TEXT NOT NULL DEFAULT (datetime('now'))
);


-- ------------------------------------------------------------------ Seeds --
INSERT OR IGNORE INTO categories (name, is_builtin) VALUES
    ('Food', 1), ('Groceries', 1), ('Transport', 1), ('Fuel', 1),
    ('Shopping', 1), ('Bills', 1), ('Entertainment', 1), ('Healthcare', 1),
    ('Education', 1), ('Travel', 1), ('Subscriptions', 1), ('Other', 1);

INSERT OR IGNORE INTO people (nickname, display_name, is_self) VALUES ('me', 'Me', 1);
