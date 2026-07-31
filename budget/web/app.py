"""FastAPI application: routes, templates, static assets.

Routes stay thin - parse the request, call a service, render. All business
rules live in `budget.services`, all SQL in `budget.repo`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import db
from ..config import Settings, load_settings
from ..models import ItemLine
from ..money import format_minor, parse_minor
from ..repo import allocations as allocations_repo
from ..repo import categories as categories_repo
from ..repo import months as months_repo
from ..repo import people as people_repo
from ..repo import transactions as transactions_repo
from ..services import allocation, classification, periods, suggestions
from ..timeutil import zone

HERE = Path(__file__).resolve().parent
DIST = HERE / "static" / "dist"   # `npm run build` output, absent until it runs


class _SpaFiles(StaticFiles):
    """Static files that answer an unknown path with index.html.

    react-router owns every route under /app, so refreshing on /app/history has
    to return the app shell and let the browser resolve it. FastAPI has never
    heard of that path and would otherwise 404 a page that works fine.

    ponytail: a genuinely missing asset also returns index.html with a 200
    instead of 404ing. Standard for SPA hosting and only ever bites during
    development, when the browser console says the same thing either way.
    """

    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            # StaticFiles *raises* on a miss rather than returning a 404, so
            # checking the response status would never fire.
            if exc.status_code != 404:
                raise
            return await super().get_response("index.html", scope)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(title="Budget", docs_url=None, redoc_url=None)
    app.state.settings = settings

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    tz = zone(settings.timezone)

    templates.env.filters["money"] = lambda minor: format_minor(minor or 0)
    templates.env.filters["when"] = lambda dt: _humanize(dt, tz)
    templates.env.filters["day"] = lambda dt: dt.astimezone(tz).strftime("%a %d %b")

    def get_conn() -> sqlite3.Connection:
        """One connection per request; sqlite3 objects are not thread-safe."""
        conn = db.init_db(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def render(request: Request, template: str, **context) -> HTMLResponse:
        context.setdefault("pending_count", 0)
        return templates.TemplateResponse(request, template, context)

    # ------------------------------------------------------------ queue ---

    def resolve_month(month: str | None) -> str:
        """Fall back to the current month for a missing or malformed value."""
        return month if periods.is_valid(month) else periods.current_month(settings.timezone)

    def current_month_pending(conn: sqlite3.Connection) -> int:
        """Badge count. Scoped to this month, so it resets on the 1st."""
        month = periods.current_month(settings.timezone)
        if months_repo.is_archived(conn, month):
            return 0  # an archived month must not keep nagging from the tab bar
        since, until = periods.month_bounds(month, settings.timezone)
        return transactions_repo.count_pending(conn, since=since, until=until)

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, month: str | None = None,
             conn: sqlite3.Connection = Depends(get_conn)):
        return queue(request, month, conn)

    @app.get("/queue", response_class=HTMLResponse)
    def queue(request: Request, month: str | None = None,
              conn: sqlite3.Connection = Depends(get_conn)):
        view = classification.month_queue(conn, resolve_month(month), settings.timezone)
        return render(
            request, "queue.html",
            view=view,
            transactions=[(t, suggestions.for_transaction(conn, t)) for t in view.transactions],
            pending_count=current_month_pending(conn),
        )

    # --------------------------------------------------------- classify ---

    @app.get("/classify/next")
    def classify_next(month: str | None = None,
                      conn: sqlite3.Connection = Depends(get_conn)):
        target_month = resolve_month(month)
        next_id = classification.next_in_month(conn, target_month, settings.timezone)
        if not next_id:
            return RedirectResponse(f"/done?month={target_month}", status_code=303)
        return RedirectResponse(f"/classify/{next_id}?month={target_month}", status_code=303)

    @app.get("/classify/{transaction_id}", response_class=HTMLResponse)
    def classify_form(
        transaction_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn),
        month: str | None = None, error: str | None = None,
    ):
        txn = transactions_repo.get(conn, transaction_id)
        if txn is None:
            return RedirectResponse("/queue", status_code=303)
        target_month = month if periods.is_valid(month) else periods.month_of(
            txn.occurred_at, settings.timezone)
        return render(
            request, "classify.html",
            txn=txn,
            month=target_month,
            month_label=periods.month_label(target_month),
            suggestion=suggestions.for_transaction(conn, txn),
            existing=transactions_repo.get_classification(conn, transaction_id),
            categories=categories_repo.list_active(conn),
            same_merchant=classification.pending_context(conn, txn),
            modes=allocation.MODE_LABELS,
            pending_count=current_month_pending(conn),
            error=error,
        )

    @app.post("/classify/{transaction_id}")
    def classify_submit(
        transaction_id: int,
        request: Request,
        conn: sqlite3.Connection = Depends(get_conn),
        expense_name: str = Form(""),
        description: str = Form(""),
        category_id: str = Form(""),
        new_category_name: str = Form(""),
        apply_to_merchant: str = Form(""),
        allocation_mode: str = Form(allocation.PERSONAL),
        month: str = Form(""),
    ):
        try:
            result = classification.classify(
                conn, transaction_id,
                expense_name=expense_name,
                description=description,
                category_id=int(category_id) if category_id.strip() else None,
                new_category_name=new_category_name or None,
                apply_to_merchant=bool(apply_to_merchant),
                allocation_mode=allocation_mode,
            )
        except classification.ClassificationError as exc:
            return classify_form(transaction_id, request, conn, month=month, error=str(exc))

        target_month = resolve_month(month)
        if result.needs_allocation:
            # Split modes need per-person detail before the split is complete.
            return RedirectResponse(
                f"/allocate/{transaction_id}?mode={result.allocation_mode}&month={target_month}",
                status_code=303)
        # Stay inside the month being worked through.
        return RedirectResponse(f"/classify/next?month={target_month}", status_code=303)

    # --------------------------------------------------------- allocation ---

    @app.get("/allocate/{transaction_id}", response_class=HTMLResponse)
    def allocate_form(
        transaction_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn),
        mode: str | None = None, month: str | None = None, error: str | None = None,
        form_state: dict | None = None,
    ):
        txn = transactions_repo.get(conn, transaction_id)
        if txn is None:
            return RedirectResponse("/queue", status_code=303)
        entry = transactions_repo.get_classification(conn, transaction_id)
        chosen = mode if mode in allocation.MODES else (
            entry.allocation_mode if entry else allocation.EQUAL)
        target_month = month if periods.is_valid(month) else periods.month_of(
            txn.occurred_at, settings.timezone)
        return render(
            request, "allocate.html",
            txn=txn,
            entry=entry,
            mode=chosen,
            mode_label=allocation.MODE_LABELS.get(chosen, chosen),
            month=target_month,
            known_people=[p.nickname for p in people_repo.list_all(conn) if not p.is_self],
            current=allocations_repo.list_for_transaction(conn, transaction_id),
            items=allocations_repo.list_items(conn, transaction_id),
            state=form_state or {},
            pending_count=current_month_pending(conn),
            error=error,
        )

    @app.post("/allocate/{transaction_id}")
    def allocate_submit(
        transaction_id: int, request: Request,
        conn: sqlite3.Connection = Depends(get_conn),
        mode: str = Form(allocation.PERSONAL),
        month: str = Form(""),
        people_count: str = Form(""),
        other_names: str = Form(""),
        participants: str = Form(""),
        # The split screens have a variable number of rows. Declaring the
        # repeated fields as lists keeps this route synchronous - an async
        # route would receive its SQLite connection from a different thread
        # than the one that opened it.
        person_nickname: list[str] = Form([]),
        person_amount: list[str] = Form([]),
        item_name: list[str] = Form([]),
        item_amount: list[str] = Form([]),
        item_people: list[str] = Form([]),
    ):
        txn = transactions_repo.get(conn, transaction_id)
        if txn is None:
            return RedirectResponse("/queue", status_code=303)

        submitted = SplitForm(
            mode=mode, people_count=people_count, other_names=other_names,
            participants=participants,
            person_rows=list(zip(person_nickname, person_amount)),
            item_rows=list(zip(item_name, item_amount, item_people)),
        )
        try:
            allocation.apply(conn, transaction_id,
                             _build_plan(txn.amount_minor, submitted))
        except allocation.AllocationError as exc:
            return allocate_form(transaction_id, request, conn, mode=mode, month=month,
                                 error=str(exc), form_state=submitted.as_state())

        return RedirectResponse(f"/classify/next?month={resolve_month(month)}", status_code=303)

    @app.post("/skip/{transaction_id}")
    def skip(transaction_id: int, month: str = Form(""),
             conn: sqlite3.Connection = Depends(get_conn)):
        classification.skip(conn, transaction_id)
        return RedirectResponse(f"/classify/next?month={resolve_month(month)}", status_code=303)

    @app.post("/queue/{month}/skip-all")
    def skip_month(month: str, conn: sqlite3.Connection = Depends(get_conn)):
        """Write off a whole month's backlog. Reversible - they become 'ignored'."""
        target_month = resolve_month(month)
        classification.skip_month(conn, target_month, settings.timezone)
        return RedirectResponse(f"/queue?month={target_month}", status_code=303)

    @app.post("/queue/{month}/archive")
    def archive_month(month: str, conn: sqlite3.Connection = Depends(get_conn)):
        """Close a month, hiding it everywhere. No transaction row is touched.

        Unlike a write-off this says nothing about the transactions themselves,
        so classified and unclassified spending disappear together and both
        come back untouched on restore.
        """
        if periods.is_valid(month):
            with db.transaction(conn):
                months_repo.archive(conn, month)
        # The month is hidden now, so land on the current one instead.
        return RedirectResponse("/queue", status_code=303)

    @app.post("/queue/{month}/unarchive")
    def unarchive_month(month: str, conn: sqlite3.Connection = Depends(get_conn)):
        if periods.is_valid(month):
            with db.transaction(conn):
                months_repo.unarchive(conn, month)
        return RedirectResponse(f"/queue?month={month}", status_code=303)

    @app.get("/done", response_class=HTMLResponse)
    def done(request: Request, month: str | None = None,
             conn: sqlite3.Connection = Depends(get_conn)):
        target_month = resolve_month(month)
        view = classification.month_queue(conn, target_month, settings.timezone)
        return render(request, "done.html", view=view,
                      summary=classification.queue_summary(conn),
                      pending_count=current_month_pending(conn))

    # ------------------------------------------------------- categories ---

    @app.get("/categories", response_class=HTMLResponse)
    def categories_page(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
        return render(request, "categories.html",
                      categories=categories_repo.list_active(conn),
                      pending_count=current_month_pending(conn))

    @app.post("/categories")
    def category_create(name: str = Form(""), conn: sqlite3.Connection = Depends(get_conn)):
        if name.strip():
            with db.transaction(conn):
                categories_repo.create(conn, name)
        return RedirectResponse("/categories", status_code=303)

    @app.post("/categories/{category_id}/rename")
    def category_rename(category_id: int, name: str = Form(""),
                        conn: sqlite3.Connection = Depends(get_conn)):
        if name.strip():
            with db.transaction(conn):
                categories_repo.rename(conn, category_id, name)
        return RedirectResponse("/categories", status_code=303)

    @app.post("/categories/{category_id}/archive")
    def category_archive(category_id: int, conn: sqlite3.Connection = Depends(get_conn)):
        with db.transaction(conn):
            categories_repo.archive(conn, category_id)
        return RedirectResponse("/categories", status_code=303)

    # ---------------------------------------------------------- history ---

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
        rows = classification.recent_classified(conn, settings.timezone, limit=100)
        return render(request, "history.html",
                      rows=[(txn, entry, allocations_repo.self_share(conn, txn.id))
                            for txn, entry in rows],
                      pending_count=current_month_pending(conn))

    @app.post("/history/{transaction_id}/undo")
    def history_undo(transaction_id: int, conn: sqlite3.Connection = Depends(get_conn)):
        classification.undo(conn, transaction_id)
        return RedirectResponse("/history", status_code=303)

    # ------------------------------------------------------------- PWA ---

    @app.get("/manifest.webmanifest")
    def manifest():
        return Response(
            (HERE / "static" / "manifest.webmanifest").read_text(encoding="utf-8"),
            media_type="application/manifest+json",
        )

    @app.get("/sw.js")
    def service_worker():
        # Must be served from the root so it can control the whole app scope.
        return Response(
            (HERE / "static" / "sw.js").read_text(encoding="utf-8"),
            media_type="application/javascript",
        )

    # -------------------------------------------------- React frontend ---
    # The React app is being built alongside the Jinja one, not in place of it.
    # It lives under /app and talks to /api; every route above is untouched and
    # keeps working with JavaScript disabled.

    @app.get("/api/health")
    def api_health(conn: sqlite3.Connection = Depends(get_conn)):
        """Smallest endpoint that proves the React app reached FastAPI."""
        return {"status": "ok", "pending": transactions_repo.count_pending(conn)}

    if DIST.is_dir():
        # Conditional: the suite and a fresh checkout have no build, and the
        # Jinja app must still boot without Node ever having run.
        app.mount("/app", _SpaFiles(directory=DIST, html=True), name="react")

    return app


def _money_field(raw: str, label: str) -> int:
    """Parse a rupee amount typed by a human into integer paisa."""
    text = (raw or "").strip()
    if not text:
        raise allocation.AllocationError(f"{label} is missing.")
    try:
        return parse_minor(text)
    except ValueError:
        raise allocation.AllocationError(f"{label} is not a number: {text!r}") from None


@dataclass(frozen=True)
class SplitForm:
    """The split screen's fields, whichever mode was used."""

    mode: str
    people_count: str = ""
    other_names: str = ""
    participants: str = ""
    person_rows: list = field(default_factory=list)   # [(nickname, amount)]
    item_rows: list = field(default_factory=list)     # [(name, amount, who)]

    def as_state(self) -> dict:
        """Echo values back, so a rejected split is never retyped."""
        return {
            "people_count": self.people_count,
            "other_names": self.other_names,
            "participants": self.participants,
            "person_rows": self.person_rows,
            "item_rows": self.item_rows,
        }


def _build_plan(total_minor: int, form: SplitForm) -> allocation.Plan:
    """Turn submitted fields into a validated allocation plan."""
    if form.mode == allocation.EQUAL:
        count = form.people_count.strip()
        if not count.isdigit():
            raise allocation.AllocationError("Enter how many people shared this.")
        return allocation.equal(total_minor, int(count),
                                allocation.parse_people_list(form.other_names))

    if form.mode == allocation.UNEQUAL:
        entries = []
        for nickname, amount in form.person_rows:
            if not nickname.strip() and not amount.strip():
                continue  # a blank spare row
            entries.append(
                (nickname, _money_field(amount, f"{nickname.strip() or 'Someone'}'s amount")))
        return allocation.unequal(total_minor, entries)

    if form.mode == allocation.ITEMIZED:
        items = []
        for name, amount, who in form.item_rows:
            if not name.strip() and not amount.strip():
                continue
            items.append(ItemLine(
                name=name,
                amount_minor=_money_field(amount, f"'{name.strip() or 'item'}' price"),
                participants=tuple(allocation.parse_people_list(who)),
            ))
        return allocation.itemized(total_minor, items)

    return allocation.personal(total_minor)


def _humanize(dt: datetime, tz) -> str:
    """'Today 16:22' / 'Yesterday 09:51' / 'Mon 12 May 18:03'."""
    local = dt.astimezone(tz)
    today = datetime.now(tz).date()
    delta = (today - local.date()).days
    if delta == 0:
        return f"Today {local:%H:%M}"
    if delta == 1:
        return f"Yesterday {local:%H:%M}"
    if delta < 7:
        return f"{local:%a} {local:%H:%M}"
    return f"{local:%d %b} {local:%H:%M}"
