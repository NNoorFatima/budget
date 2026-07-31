# Budget Tracker — Project Context

Comprehensive context for this project. Written for a person or a fresh
session picking it up cold. Last updated 2026-07-30.

For setup and commands see `README.md`. This file covers *why* things are the
way they are — the decisions, the real-world findings, and the traps.

---

## 1. What this is

A personal spending tracker for **NayaPay** (Pakistani fintech wallet + Visa
card). It reads NayaPay's transaction notification emails from Gmail, extracts
what the bank reported, and asks the user only for what the bank cannot know:
what the spend was for, which category, and how it was split between people.

The user is in Karachi, Pakistan. Currency is PKR. Timezone Asia/Karachi.

**The original goal, in the user's words:** eliminate manual expense entry, and
support shared expenses — solo, split equally, split unequally, or itemised
per-person — while keeping an accurate personal budget ledger.

---

## 2. Current status

| Phase | Scope | State |
|---|---|---|
| 1 | Email detection, extraction, dedupe | **Done** |
| 2 | Notification + classification (name, category) | **Done** |
| 3 | Allocation / splitting | **Done** |
| 4 | Validation (shares reconcile to total) | **Done** |
| 5 | Structured storage | **Done** |
| 6 | Merchant learning | **Done** (pulled forward into Phase 2) |
| 7 | Monthly budgets per category | Not started |
| 8 | Settlement tracking | Groundwork only |
| 9 | Excel export, reports, dashboard | Not started |
| — | Month archiving | **Done** (2026-07-30) |

**Real data ingested:** 503 emails over 90 days → 489 parsed, 14 ignored,
**0 quarantined**. 322 spending transactions, 153 credits, 7 reversals.

155 tests pass (`python -m unittest discover -s tests -t .`).

**Next is a frontend migration to React + shadcn/ui** (see section 12), agreed
2026-07-30. Phase 8 remains the natural next *feature* — the allocation data
exists and `repo/allocations.py::outstanding_by_person` is written and tested.

---

## 3. How it runs

Poller and web app run on the user's **Windows PC**. The user opens the app
**from their phone** over the same WiFi (`http://<pc-ip>:8000`) and has
installed it to the home screen as a PWA. It has been confirmed working on the
phone.

Hosting is deliberately unresolved — the user said "it can continue to run on
my pc or any free server, let's figure out this part later". All config is env
vars with project-relative paths, so moving to a VPS is a copy-paste.

```
python -m budget auth      # one-time Gmail OAuth
python -m budget poll      # ingest (--watch to loop)
python -m budget serve     # the mobile web app
```

---

## 4. Architecture

Strict layering. Each layer only knows the one below it.

```
budget/
  config.py      env/.env settings, paths relative to project root
  db.py          connection, schema application, sync bookmarks
  schema.sql     full schema for all 9 phases
  models.py      domain dataclasses passed between layers
  money.py       integer-paisa arithmetic, exact splitting
  timeutil.py    timezone lookup with a diagnosable failure
  parser.py      email -> ParsedTransaction (the calibration surface)
  gmail.py       OAuth + read-only fetching
  ingest.py      fetch -> classify -> extract -> dedupe -> store
  cli.py         command line entry points
  repo/          EVERY SQL statement in the app
  services/      business rules, framework-free
  notify/        pluggable notification backends
  web/           FastAPI routes, Jinja2 templates, PWA assets
```

**Rules that matter:**

- No SQL outside `repo/`. Routes never touch `sqlite3`.
- No framework imports in `services/`. It is testable without HTTP.
- CLI and web call the **same services**, so behaviour cannot drift.
- Repos return domain objects from `models.py`, never `sqlite3.Row`, so no
  other layer sees a column name.

**Stack:** Python 3.13, SQLite (stdlib), FastAPI + Uvicorn + Jinja2, no ORM, no
JS framework, no build step. Progressive enhancement — every screen works with
JavaScript disabled.

---

## 5. Data model

The central idea: **immutable bank facts are kept strictly separate from
user-supplied enrichment.** Re-classifying an expense never touches what the
bank said, which makes every user action reversible.

- `emails` — raw audit trail. Every fetched email lands here exactly once,
  including unparseable ones.
- `transactions` — what the bank reported. `amount_minor` is the **full cash
  outflow**, fee included.
- `classifications` — user enrichment: expense name, note, category, mode.
- `allocations` — per-person shares. The row where `people.is_self = 1` is the
  user's actual budget figure.
- `items` + `item_participants` — itemised bill lines.
- `archived_months` — one row per closed month. Month-level on purpose: no
  transaction row is ever touched, so archiving cannot lose bank data.
- `people`, `categories`, `merchant_rules`, `budgets`, `sync_state`.

**Money is integer minor units (paisa) everywhere. No floats, ever.**

**Timestamps stored UTC, displayed Asia/Karachi.** The time inside the email
body wins over Gmail's delivery time.

### Transaction statuses

| Status | Meaning |
|---|---|
| `pending_classification` | a debit awaiting user input — the queue |
| `classified` | done |
| `ignored` | skipped or written off (reversible) |
| `credit_received` | money in; never enters the queue |
| `reversal` | this row undoes another |
| `reversed` | this row was undone; excluded from the budget |

---

## 6. What NayaPay emails actually look like

**This section is the hard-won part.** The parser was rewritten twice because
early assumptions were wrong. Everything here came from ~500 real emails.

### The bug that hid everything

NayaPay sends a **1-byte `text/plain` part (a single space)** alongside a
~33 KB `text/html` body. The original code preferred `text/plain` because it
existed, so it returned `" "` and discarded every email. **477 of 503 emails
were silently dropped** and the 26 that survived were parsed from the subject
line alone. `gmail.py::extract_body` now requires a plain part to have real
content before preferring it.

### Six templates, one reliable signal

Bodies vary enormously — a card receipt is a full label/value table, while an
incoming transfer collapses to a single unlabelled line:

```
287 FATIMA NISAR 6a4228a0e8a6c02bf5beb785 29 Jun 2026, 01:11 PM fatimanisar411
```

Subjects, by contrast, follow a small fixed set of shapes. **The subject drives
kind, direction and amount; the body enriches.**

| Subject shape | Meaning |
|---|---|
| `You sent Rs. X to NAME` | outgoing transfer |
| `You got Rs. X from NAME` | incoming transfer |
| `You spent Rs. X at MERCHANT` | card purchase |
| `You topped up your mobile balance with Rs. X` | **money OUT** |
| `You paid your postpaid bill of Rs. X` | money out |
| `You subscribed to a mobile bundle of Rs. X` | money out |
| `Transaction of Rs. X reversed` | reversal — money back |
| `An online transaction of Rs. X at M failed` | **must not be booked** |
| `Card Authorization` | no money moves |
| `Your OTP is NNNNNN` | ignore |

### Things that will bite you

1. **Direction is never spelled out.** No "debited"/"credited" wording exists
   anywhere. It comes from the subject verb, the signed header figure
   (`- Rs. 1,499`), and the `Amount Paid` vs `Amount Received` label.

2. **Every email carries a security footer** reading *"...will never ask you
   for your password, MPIN, OTP or debit card PIN"*. Left in place, every
   single email classifies as an OTP notification. It is stripped first.

3. **"You topped up your mobile balance" is money OUT.** The wording reads as
   incoming funds and originally filed every top-up as income.

4. **`Total Amount` is the figure that left the account** — it includes the
   service fee. `Amount Sent` excludes it and under-reports.

5. **Bodies are label/value tables split across lines**, not `Label: value`.
   A generic `^merchant` rule reads "Merchant Category" and returns the string
   "Category". Labels are matched exactly against the *following* line.

6. **Failed and successful attempts both arrive**, minutes apart, for the same
   amount. Booking both double-counts.

7. **Reversals name the original** via "Reference Transaction ID" — and Gmail
   lists newest-first, so the reversal is normally processed *before* the
   transaction it cancels. Ingestion replays oldest-first **and** backfills the
   link from either side.

8. **Account masking uses U+25CF (`●`)**, not the bullet character.

9. **Merchant strings are noisy acquirer text** — `Foodpanda Karachi
   Pakista000000000`, `FOOD PANDA KARACHI PK`. Both `merchant_raw` and
   `merchant_normalized` are stored: learning needs a stable key, auditing
   needs the original.

### Calibration loop

`parser.py` is table-driven. Every field has alternative patterns tried in
order, and the winning pattern is recorded in `matched_rules` — so when a
template changes, the result tells you exactly what to fix.

```
python -m budget quarantine            # what failed and why
python -m budget quarantine --show 12  # read the body
# append one regex to the relevant rule list in parser.py
python -m budget parse-file samples/...
python -m budget poll --days 30
```

Add the new shape to `tests/fixtures.py` so it stays covered.

---

## 7. Key decisions and why

**Nothing is silently dropped.** Unparseable mail is quarantined with its full
body and a reason, recoverable after a pattern fix.

**Ambiguity is never guessed.** If direction or amount cannot be read with
confidence, the email is quarantined rather than booked with a plausible but
wrong figure. A credit booked as an expense corrupts the budget invisibly.

**Duplicates: two tiers.** Gmail message id and the bank's own transaction id
are hard keys — a repeat is skipped. Same merchant + amount within a short
window is only *flagged*, never blocked: two coffees minutes apart are both
real, and swallowing one understates spending. Reversals are exempt, since one
legitimately mirrors the transaction it cancels.

**Credits never enter the queue.** Money in is not an expense.

**The queue is scoped to a calendar month.** This is what makes it
self-clearing — on 1 August it reads zero with no scheduled job. Months are
bounded in **local** time: a purchase at 02:00 on 1 August in Karachi is 21:00
on 31 July UTC, and grouping by UTC month would file it wrongly.

**Nothing is deleted at a month boundary.** Older unclassified months stay
behind month chips. Silently writing off 211 transactions would under-report
those months forever. There is an explicit, reversible "Write off" action.

**Archive and write-off are deliberately different things.** Write-off is
per-transaction and sets `status = ignored` — "I will never classify these".
Archive is per-month and sets nothing on the transaction — "stop showing me
this month at all", hiding classified spending too. Archiving is stored as one
row in `archived_months` rather than a flag on each transaction because that
makes restore a single delete, keeps bank facts immutable, and automatically
hides mail that arrives *later* into an already-closed month. Archived months
drop out of the month chips, the backlog totals, history, and the tab badge;
opening one by URL still shows it, with a Restore button, so an archived month
is never a dead end. The current month cannot be archived — that would hide the
month actively being logged into.

**Splitting keeps two numbers.** `transactions.amount_minor` is what left the
account; `allocations` is who owes what. The difference is money the user
fronted — which is exactly what settlement tracking needs.

**Rounding remainders go to the user.** Rs 1,000 ÷ 3 → 333.34 / 333.33 /
333.33. Without this, validation would reject such splits forever.

**Unnamed people become one `others` row.** Storing only the user's share
would break the sum-to-total invariant. Inventing `person2`/`person3` would
pollute the people table permanently and you cannot settle with an anonymous
person anyway.

**Bulk apply forces "just me".** One split cannot describe 19 different
transfers.

**Merchant learning was pulled forward from Phase 6** because the real backlog
is 19 transfers to one person, 22 from another. Without it the queue is
unusable.

---

## 8. Environment traps

**`pip.exe` is blocked by Device Guard (WDAC)** on this machine. It is an
unsigned launcher shim. `python.exe` is signed, so always invoke console tools
as modules: `python -m pip`, `python -m pytest`, `python -m uvicorn`. This is
machine policy — reinstalling Python will not help and will regenerate the
same blocked stubs.

**Windows ships no system timezone database.** `tzdata` is a real dependency;
without it every command fails on `Asia/Karachi`. It is in `requirements.txt`,
and `timeutil.py` turns the failure into an actionable message instead of a
traceback.

**Gmail OAuth tokens expire after 7 days** while the app is in "Testing"
status on the consent screen. Click **Publish app** to avoid the poller
silently stopping. It stays private.

**The service worker will not register over a plain LAN IP** — browsers require
a secure context. The app still works and still installs on Android; offline
shell caching needs HTTPS via Tailscale or a tunnel.

**Test-client gotcha:** this Starlette version **silently drops** `data=` when
passed as a list of tuples. Use dict-with-lists for repeated form fields. Real
browser form encoding is unaffected.

---

## 9. Notifications

`notify/` is an interface with swappable backends, selected by
`BUDGET_NOTIFIER`. **ntfy** is the default choice: one HTTP POST, no HTTPS of
your own, no service worker, no keys — just the ntfy app and a secret topic.
Uses stdlib `urllib`, no dependency.

Delivery failures never break ingestion; a dropped ping is an annoyance, a
crashed poller loses transactions.

A batch of more than three collapses into one summary message, so a first sync
does not buzz hundreds of times.

**Notifications are only as timely as the poller.** Nothing fires while the
machine running `poll --watch` is asleep. That is the real constraint, not the
push technology.

---

## 10. Testing

155 tests, `unittest` (stdlib), no pytest dependency.

- `test_parser.py` — real NayaPay layouts, personal values substituted
- `test_ingest.py` — dedupe, reversals, quarantine, body extraction
- `test_periods.py` — month scoping, local-time boundaries, archiving
- `test_allocation.py` — split maths, validation, persistence, routes
- `test_services.py` — classification, suggestions, notifications
- `test_web.py` — routes
- `test_money.py` — paisa arithmetic

`tests/fixtures.py` reproduces real email layouts exactly, with personal values
substituted since it is committed. It is the regression net against NayaPay
changing a template.

Web tests re-date fixtures into the current month, because the queue defaults
to the current month and pinned dates would fail once that month passed.

---

## 11. Open questions

- **Hosting.** PC vs free VPS is deliberately deferred. It determines
  notification timeliness and whether HTTPS (and real Web Push) is available.
- **Backlog.** 211 unclassified transactions from April–June are parked behind
  month chips. Classify, write off, or archive is still undecided — archiving
  now makes "hide it and move on" a non-destructive option.
- **Excel.** The original pitch centred on an Excel sheet. The design moved to
  SQLite as the system of record with Excel as a Phase 9 *export*. Worth
  confirming that still matches expectations.

---

## 12. Planned frontend migration — React + shadcn/ui

Agreed 2026-07-30. **Not yet started.** The stated goal is as much learning
professional React as improving the app, which is the honest justification:
the current frontend is ~1,020 lines with no build step, and a React version
of the same features is roughly 3,500–4,500 lines plus a JSON API that does
not exist yet. On engineering economics alone this is a bad trade; as a way to
learn production React on a codebase the user cares about, it is a fair one.

**What makes it feasible:** the strict layering. React replaces
`web/templates` + `web/static` only. `repo/`, `services/`, `parser.py`,
`ingest.py`, `gmail.py`, `notify/` are untouched.

**Decided stack:** Vite + React + **TypeScript with a branded `Paisa` type**
(a float reaching a minor-units function becomes a compile error — the highest
value type safety for this app), Tailwind + shadcn/ui, TanStack Query for
server state, react-router, react-hook-form + zod. **No Redux or Zustand** —
this app has almost no client state; server data belongs to TanStack Query and
the selected month belongs in the URL, exactly as it does today.

**Decided approach:** the JSON API is added **incrementally beside the Jinja
routes**, one feature at a time, so the app never stops working and the old UI
stays as a reference implementation until final cleanup.

**Phase order and why:** setup → tokens → shared primitives → layout → API →
queue → classify → **allocate last**. Allocate is last because it needs
`useFieldArray`, derived state and discriminated-union validation all at once;
doing it after the simpler screens means the idioms are already familiar.

**Notable findings from analysing the current frontend:**

- The design tokens (`--bg`, `--surface`, `--accent`, …) and the
  `prefers-color-scheme` block map almost 1:1 onto shadcn's CSS-variable
  theming. The palette survives intact.
- Mobile ergonomics are hand-built and **absent from shadcn defaults**: 44px
  tap targets, bottom tab bar, `env(safe-area-inset-*)`, `viewport-fit=cover`,
  `inputmode="decimal"` on money fields. All of this must be re-added
  deliberately. shadcn has no bottom-nav component at all.
- `app.js` (154 lines) is the strongest argument for the migration: it clones
  DOM rows and rebuilds chip elements with `innerHTML` on every keystroke. It
  deletes entirely once `useFieldArray` owns that state.
- `allocate.html` has three-level nested template branching and is the one
  file marked **rewrite** rather than refactor.
- **A property is deliberately being given up:** every screen currently works
  with JavaScript disabled. That ends with this migration. For a single-user
  app on the user's own phone it costs nothing real, but it is a decision, not
  an accident.
