"""Command line entry points for Phase 1."""

from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db, gmail
from .config import Settings, load_settings
from .ingest import IngestResult, Outcome, poll_once, resolve_after_epoch
from .money import format_minor
from .notify import build_notifier
from .parser import ParseError, classify_kind, html_to_text, parse_transaction
from .repo import transactions as transactions_repo
from .services import notifications
from .timeutil import TimezoneUnavailable, zone

_SYMBOL = {
    Outcome.INGESTED: "+",
    Outcome.FLAGGED: "!",
    Outcome.REVERSAL: "~",
    Outcome.ALREADY_SEEN: ".",
    Outcome.DUPLICATE: "=",
    Outcome.IGNORED: "-",
    Outcome.QUARANTINED: "?",
}


def _local(iso_utc: str, tz_name: str) -> str:
    return datetime.fromisoformat(iso_utc).astimezone(zone(tz_name)).strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ commands


def cmd_auth(args: argparse.Namespace, settings: Settings) -> int:
    try:
        gmail.get_credentials(settings, allow_interactive=True)
    except gmail.GmailAuthError as exc:
        print(f"Auth failed: {exc}", file=sys.stderr)
        return 1
    print(f"Authorised. Token saved to {settings.token_path}")
    return 0


def cmd_poll(args: argparse.Namespace, settings: Settings) -> int:
    conn = db.init_db(settings.db_path)
    notifier = build_notifier(settings)
    new_pending: list[int] = []

    def report(msg: gmail.FetchedMessage, result: IngestResult) -> None:
        if result.outcome in {Outcome.INGESTED, Outcome.FLAGGED} and result.transaction_id:
            txn = transactions_repo.get(conn, result.transaction_id)
            if txn and txn.status == transactions_repo.PENDING:
                new_pending.append(txn.id)
        if result.outcome is Outcome.ALREADY_SEEN and not args.verbose:
            return
        subject = (msg.subject or "(no subject)")[:60]
        print(f"  {_SYMBOL[result.outcome]} {subject:<60}  {result.outcome.value}: {result.detail}")

    while True:
        new_pending.clear()
        after = resolve_after_epoch(conn, settings, args.days)
        print(f"Polling Gmail for mail after {datetime.fromtimestamp(after).strftime('%Y-%m-%d %H:%M')} ...")
        try:
            summary = poll_once(conn, settings, days=args.days, limit=args.limit, on_result=report)
        except gmail.GmailAuthError as exc:
            print(f"Auth error: {exc}", file=sys.stderr)
            return 1
        parts = [f"{k}={v}" for k, v in sorted(summary.items()) if v]
        print("  " + (", ".join(parts) if parts else "nothing new"))
        if summary.get(Outcome.QUARANTINED.value):
            print("  Some emails could not be parsed - run `python -m budget quarantine`.")

        if new_pending and not args.no_notify:
            txns = [t for t in (transactions_repo.get(conn, i) for i in new_pending) if t]
            sent = notifications.announce(notifier, settings.base_url, txns)
            if sent:
                print(f"  Notified via {notifier.name} ({sent} message(s)).")

        if not args.watch:
            return 0
        time.sleep(settings.poll_interval)


def cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    if not settings.db_path.exists():
        print(f"No database yet at {settings.db_path}. Run `python -m budget poll` first.")
        return 0
    conn = db.init_db(settings.db_path)

    print(f"Database: {settings.db_path}")
    last = db.get_state(conn, "last_internal_date_ms")
    if last:
        seen = datetime.fromtimestamp(int(last) / 1000, tz=zone("UTC"))
        print(f"Last email seen: {seen.astimezone(zone(settings.timezone)):%Y-%m-%d %H:%M} ({settings.timezone})")

    print("\nEmails by outcome:")
    for row in conn.execute(
        "SELECT parse_status, COUNT(*) n FROM emails GROUP BY parse_status ORDER BY n DESC"
    ):
        print(f"  {row['parse_status']:<14} {row['n']}")

    print("\nTransactions by status:")
    for row in conn.execute(
        "SELECT status, COUNT(*) n, SUM(amount_minor) total FROM transactions GROUP BY status ORDER BY n DESC"
    ):
        print(f"  {row['status']:<24} {row['n']:>4}   {format_minor(row['total'] or 0)}")

    flagged = conn.execute(
        "SELECT COUNT(*) n FROM transactions WHERE possible_duplicate_of IS NOT NULL"
    ).fetchone()["n"]
    if flagged:
        print(f"\n{flagged} transaction(s) flagged as possible duplicates - `python -m budget pending --flagged`")
    return 0


def cmd_pending(args: argparse.Namespace, settings: Settings) -> int:
    """Preview the classification queue that Phase 2 will consume."""
    conn = db.init_db(settings.db_path)
    where = "status = 'pending_classification'"
    if args.flagged:
        where += " AND possible_duplicate_of IS NOT NULL"
    rows = conn.execute(
        f"""SELECT id, occurred_at_utc, merchant_raw, merchant_normalized, amount_minor,
                   currency, payment_method, possible_duplicate_of
            FROM transactions WHERE {where}
            ORDER BY occurred_at_utc DESC LIMIT ?""",
        (args.limit,),
    ).fetchall()
    if not rows:
        print("Nothing pending.")
        return 0
    for row in rows:
        flag = f"  [possible duplicate of #{row['possible_duplicate_of']}]" if row["possible_duplicate_of"] else ""
        merchant = row["merchant_normalized"] or row["merchant_raw"] or "(unknown merchant)"
        print(f"#{row['id']:<5} {_local(row['occurred_at_utc'], settings.timezone)}  "
              f"{format_minor(row['amount_minor'], row['currency']):>14}  {merchant}{flag}")
    print(f"\n{len(rows)} pending.")
    return 0


def cmd_quarantine(args: argparse.Namespace, settings: Settings) -> int:
    conn = db.init_db(settings.db_path)
    if args.show:
        row = conn.execute("SELECT * FROM emails WHERE id = ?", (args.show,)).fetchone()
        if not row:
            print(f"No email #{args.show}", file=sys.stderr)
            return 1
        print(f"Subject : {row['subject']}\nFrom    : {row['from_addr']}\n"
              f"Received: {_local(row['received_at_utc'], settings.timezone)}\n"
              f"Kind    : {row['kind']}\nStatus  : {row['parse_status']}\n"
              f"Error   : {row['parse_error']}\n{'-' * 70}\n{row['body_text']}")
        return 0

    rows = conn.execute(
        """SELECT id, subject, parse_error, received_at_utc FROM emails
           WHERE parse_status = 'quarantined' ORDER BY internal_date_ms DESC LIMIT ?""",
        (args.limit,),
    ).fetchall()
    if not rows:
        print("Quarantine is empty.")
        return 0
    for row in rows:
        print(f"#{row['id']:<5} {_local(row['received_at_utc'], settings.timezone)}  "
              f"{(row['subject'] or '')[:50]:<50}  {row['parse_error']}")
    print(f"\n{len(rows)} quarantined. Inspect one with `python -m budget quarantine --show <id>`,")
    print("then add a matching pattern to the rule tables in budget/parser.py and re-poll.")
    return 0


def cmd_dump(args: argparse.Namespace, settings: Settings) -> int:
    """Save raw NayaPay emails to disk so the parser can be calibrated against them."""
    out_dir = Path(args.out) if args.out else settings.sample_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    service = gmail.build_service(settings, allow_interactive=False)
    query = gmail.build_query(settings.senders, None)
    if args.days:
        query += f" newer_than:{args.days}d"
    ids = gmail.list_message_ids(service, query, max_results=args.limit)
    print(f"Found {len(ids)} message(s) matching: {query}")
    for message_id in ids:
        msg = gmail.fetch_message(service, message_id)
        stamp = msg.received_at_utc.astimezone(zone(settings.timezone)).strftime("%Y%m%d-%H%M")
        slug = re.sub(r"[^A-Za-z0-9]+", "-", (msg.subject or "no-subject"))[:40].strip("-")
        path = out_dir / f"{stamp}_{slug}_{message_id[:8]}.txt"
        path.write_text(
            f"Subject: {msg.subject}\nFrom: {msg.from_addr}\n"
            f"Date: {msg.received_at_utc.isoformat()}\n\n{msg.body_text}",
            encoding="utf-8",
        )
        print(f"  {path.name}  [{classify_kind(msg.subject, msg.body_text)}]")
    print(f"\nSaved to {out_dir}. These contain real account details - `samples/` is gitignored.")
    return 0


def cmd_parse_file(args: argparse.Namespace, settings: Settings) -> int:
    """Dry-run the parser on a saved email. The calibration loop lives here."""
    path = Path(args.path)
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() in {".html", ".htm"} or "<html" in text[:2000].lower():
        text = html_to_text(text)

    # `dump` writes Subject/From/Date headers above the body; strip them so
    # the parser sees exactly what it sees during a real poll.
    subject = ""
    lines = text.split("\n")
    while lines and (match := re.match(r"(Subject|From|Date):\s*(.*)", lines[0])):
        if match.group(1) == "Subject":
            subject = match.group(2).strip()
        lines.pop(0)
    text = "\n".join(lines)

    kind = classify_kind(subject, text)
    print(f"Subject      : {subject}")
    print(f"Classified as: {kind}")
    if kind not in {"transaction", "reversal"}:
        print("Not a bookable transaction - it would be recorded and ignored.")
        return 0
    try:
        parsed = parse_transaction(
            subject, text,
            fallback_dt=datetime.now(timezone.utc),
            timezone_name=settings.timezone,
        )
    except ParseError as exc:
        print(f"QUARANTINED: {exc}", file=sys.stderr)
        return 1

    print(f"  direction     : {parsed.direction}")
    print(f"  amount        : {format_minor(parsed.amount_minor, parsed.currency)}")
    print(f"  occurred at   : {parsed.occurred_at_utc.astimezone(zone(settings.timezone))} ({settings.timezone})")
    if parsed.fee_minor:
        print(f"  service fee   : {format_minor(parsed.fee_minor, parsed.currency)} (included in amount)")
    print(f"  counterparty  : {parsed.merchant_raw}")
    print(f"  normalized    : {parsed.merchant_normalized}")
    print(f"  txn type      : {parsed.transaction_type}")
    print(f"  merchant cat  : {parsed.merchant_category}")
    print(f"  txn id        : {parsed.external_txn_id}")
    if parsed.reverses_external_id:
        print(f"  reverses      : {parsed.reverses_external_id}")
    print(f"  method        : {parsed.payment_method}")
    print(f"  account tail  : {parsed.account_tail}")
    print(f"  matched rules : {parsed.matched_rules}")
    if parsed.matched_rules.get("occurred_at") == "gmail_delivery_time":
        print("  NOTE: no date found in the body; delivery time was used instead.")
    return 0


# -------------------------------------------------------------------- parser


def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    """Run the mobile web app."""
    try:
        import uvicorn
    except ImportError:
        print("uvicorn is missing. Install it with:\n  python -m pip install -r requirements.txt",
              file=sys.stderr)
        return 1

    from .web import create_app

    db.init_db(settings.db_path).close()
    host = args.host or settings.web_host
    port = args.port or settings.web_port
    print(f"Serving on http://{host}:{port}")
    if host == "0.0.0.0":
        print(f"On your phone (same WiFi): http://{_lan_ip()}:{port}")
        print("Then use your browser's 'Add to Home Screen' to install it as an app.")
    uvicorn.run(create_app(settings), host=host, port=port, log_level="warning")
    return 0


def cmd_notify_test(args: argparse.Namespace, settings: Settings) -> int:
    notifier = build_notifier(settings)
    if notifier.name == "none":
        print("Notifications are off. Set BUDGET_NOTIFIER=ntfy and BUDGET_NTFY_TOPIC in .env.")
        return 1
    ok = notifier.send("Budget test", "If you can see this, notifications work.",
                       url=f"{settings.base_url}/queue")
    print(f"Sent via {notifier.name}: {'delivered' if ok else 'FAILED - check the topic and network'}")
    return 0 if ok else 1


def _lan_ip() -> str:
    """Best guess at this machine's address on the local network."""
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))  # no packets sent; just picks the route
        return sock.getsockname()[0]
    except OSError:
        return "localhost"
    finally:
        sock.close()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="budget", description="NayaPay budget tracker - Phase 1")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("auth", help="run the one-time Gmail OAuth consent flow").set_defaults(func=cmd_auth)

    poll = sub.add_parser("poll", help="fetch and ingest new NayaPay emails")
    poll.add_argument("--days", type=int, help="ignore the bookmark and rescan this many days")
    poll.add_argument("--limit", type=int, help="cap the number of messages processed")
    poll.add_argument("--watch", action="store_true", help="keep polling on the configured interval")
    poll.add_argument("--verbose", action="store_true", help="also report already-seen emails")
    poll.add_argument("--no-notify", action="store_true", help="do not send notifications")
    poll.set_defaults(func=cmd_poll)

    serve = sub.add_parser("serve", help="run the mobile web app")
    serve.add_argument("--host", help="default: BUDGET_WEB_HOST (0.0.0.0)")
    serve.add_argument("--port", type=int, help="default: BUDGET_WEB_PORT (8000)")
    serve.set_defaults(func=cmd_serve)

    sub.add_parser("notify-test", help="send a test notification").set_defaults(func=cmd_notify_test)

    status = sub.add_parser("status", help="show ingestion counts")
    status.set_defaults(func=cmd_status)

    pending = sub.add_parser("pending", help="list transactions awaiting classification")
    pending.add_argument("--limit", type=int, default=50)
    pending.add_argument("--flagged", action="store_true", help="only possible duplicates")
    pending.set_defaults(func=cmd_pending)

    quarantine = sub.add_parser("quarantine", help="inspect emails that failed to parse")
    quarantine.add_argument("--show", type=int, help="print one quarantined email in full")
    quarantine.add_argument("--limit", type=int, default=25)
    quarantine.set_defaults(func=cmd_quarantine)

    dump = sub.add_parser("dump", help="save raw NayaPay emails for parser calibration")
    dump.add_argument("--days", type=int, default=90)
    dump.add_argument("--limit", type=int, default=25)
    dump.add_argument("--out", help="output directory (default: samples/)")
    dump.set_defaults(func=cmd_dump)

    parse_file = sub.add_parser("parse-file", help="dry-run the parser against a saved email")
    parse_file.add_argument("path")
    parse_file.set_defaults(func=cmd_parse_file)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    settings = load_settings()
    try:
        return args.func(args, settings)
    except TimezoneUnavailable as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
