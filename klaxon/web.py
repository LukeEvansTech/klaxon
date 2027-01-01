"""Pages, the phone's routes and Alertmanager's webhook. Sign-in is the gateway's job."""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Body, Depends, FastAPI, Form
from fastapi import Path as InPath
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fieldkit import api, design, guard, metrics, pages
from fieldkit.db import DB
from pydantic import AwareDatetime

from . import board, reports, store, words
from .config import Settings

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
TABS = [
    ("now", "Now", "/"),
    ("history", "History", "/history"),
    ("silences", "Silences", "/silences"),
    ("noisiest", "Noisiest", "/noisiest"),
    ("reports", "Reports", "/reports"),
    ("notifications", "Notifications", "/notifications"),
]
Fingerprint = InPath(pattern=r"^[0-9a-f]{1,32}$")
SilenceId = InPath(pattern=r"^[0-9A-Za-z-]{1,64}$")


def create_app(s: Settings, db: DB, start_reading: bool = False) -> FastAPI:
    app = FastAPI(title="klaxon", docs_url=None, redoc_url=None, openapi_url=None)
    tpl = Jinja2Templates(directory=HERE / "templates")
    c = s.common
    design.mount(app)
    pages.register(tpl.env, "klaxon", TABS, tz=c.timezone)
    if not s.hosts:
        log.warning("No allowed hosts are configured (set KLAXON_ALLOWED_HOSTS): localhost only")
    app.add_middleware(guard.HostGuard, hosts=s.hosts)
    ours = [Depends(guard.same_origin)]

    def show(request: Request, page: str, nav: str, status: int = 200, **more: Any) -> HTMLResponse:
        shared = {"nav": nav, "version": c.version, "sign_out_url": c.sign_out_url}
        return tpl.TemplateResponse(request, page, {**shared, **more}, status_code=status)

    @app.get("/", response_class=HTMLResponse)
    def now(request: Request):
        try:
            return show(request, "now.html", "now", board=board.now(db, s))
        except board.Unread as e:
            return show(
                request, "now.html", "now", e.status, failed=e.error, read_at=store.last_read(db)
            )

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request, q: str = ""):
        q = q.strip()
        asked = pages.page_number(request)
        rows, total = store.ended(db, q, asked)
        pg = pages.pager(asked, store.PER_PAGE, total)
        return show(
            request, "history.html", "history", alerts=[board.past(r) for r in rows], pg=pg, q=q
        )

    @app.get("/history/{number}", response_class=HTMLResponse)
    def occurrence(request: Request, started: str, number: str = Fingerprint):
        row = store.occurrence(db, number, started)
        if row is None:
            raise pages.not_found("This firing is no longer in History", "Open History", "/history")
        return show(request, "alert.html", "history", a=board.past(row))

    @app.get("/noisiest", response_class=HTMLResponse)
    def noisiest(request: Request):
        return show(request, "noisiest.html", "noisiest", rules=board.noisiest(db))

    def silence_list(request: Request, status: int = 200, notices: Any = ()) -> HTMLResponse:
        try:
            got = board.silences(db, s)
        except board.Unread as e:
            return show(request, "silences.html", "silences", e.status, failed=e.error)
        return show(request, "silences.html", "silences", status, got=got, notices=notices)

    @app.get("/silences", response_class=HTMLResponse)
    def silences(request: Request):
        return silence_list(request)

    @app.post("/silences/{number}/end", dependencies=ours)
    def page_end_any(request: Request, number: str = SilenceId):
        try:
            board.end_any(db, s, number)
        except api.Problem as e:
            return silence_list(request, e.status, [("bad", e.error)])
        return RedirectResponse("/silences", 303)

    @app.get("/alerts/{number}", response_class=HTMLResponse)
    def alert(request: Request, number: str = Fingerprint):
        try:
            return show(request, "alert.html", "now", a=board.one(db, s, number))
        except board.Unread as e:
            return show(request, "alert.html", "now", e.status, failed=e.error)

    def change(request: Request, number: str, call: Any) -> Any:
        """Do it and go back to the alert, or say on its page why it was refused."""
        try:
            call()
        except api.Problem as e:
            try:
                a = board.one(db, s, number)
            except api.Problem:
                return show(request, "alert.html", "now", e.status, failed=e.error)
            return show(request, "alert.html", "now", e.status, a=a, notices=[("bad", e.error)])
        return RedirectResponse(f"/alerts/{number}", 303)

    @app.post("/alerts/{number}/silence", dependencies=ours)
    def page_silence(request: Request, number: str = Fingerprint, hours: int = Form()):
        return change(request, number, lambda: board.silence(db, s, number, hours))

    @app.post("/alerts/{number}/silence/end", dependencies=ours)
    def page_end(request: Request, number: str = Fingerprint):
        return change(request, number, lambda: board.end_silence(db, s, number))

    def label_form(
        request: Request, number: str, status: int = 200, error: str = "", **asked: Any
    ) -> HTMLResponse:
        try:
            a = board.one(db, s, number)
        except api.Problem as e:
            return show(request, "alert.html", "now", e.status, failed=e.error)
        soon = dt.datetime.now(ZoneInfo(c.timezone)) + dt.timedelta(hours=4)
        asked = {"names": ["alertname"], "ends": f"{soon:%Y-%m-%dT%H:%M}", "why": "", **asked}
        asked["matcher"] = words.matcher
        return show(request, "silence.html", "now", status, a=a, error=error, **asked)

    @app.get("/alerts/{number}/silences", response_class=HTMLResponse)
    def silence_form(request: Request, number: str = Fingerprint):
        return label_form(request, number)

    @app.post("/alerts/{number}/silences", dependencies=ours)
    def page_silence_by(
        request: Request,
        number: str = Fingerprint,
        label: list[str] = Form([]),
        ends: str = Form(""),
        why: str = Form("", max_length=200),
        step: str = Form("review"),
        expected: str = Form(""),
    ):
        if step == "edit":
            return label_form(request, number, names=label, ends=ends, why=why)
        try:
            try:
                at = dt.datetime.fromisoformat(ends).replace(tzinfo=ZoneInfo(c.timezone))
            except ValueError as e:
                raise api.Problem(422, "Choose when it ends") from e
            if step != "confirm":
                a = board.one(db, s, number)
                chosen = board.selected(a, label, at)
                return show(
                    request,
                    "silence.html",
                    "now",
                    a=a,
                    chosen=chosen,
                    ends=ends,
                    until=at.strftime("%d %b %Y, %H:%M %Z"),
                    why=why,
                    expected=json.dumps(chosen),
                    rule_only=set(chosen) == {"alertname"},
                )
            try:
                shown = json.loads(expected)
            except ValueError as e:
                raise api.Problem(422, "Review the selection again") from e
            if not isinstance(shown, dict):
                raise api.Problem(422, "Review the selection again")
            board.silence_by(db, s, number, label, at, why, expected=shown)
        except api.Problem as e:
            return label_form(request, number, e.status, e.error, names=label, ends=ends, why=why)
        return RedirectResponse("/silences", 303)

    @app.get("/api/v1/now")
    def api_now() -> dict[str, Any]:
        return board.now(db, s)

    @app.get("/api/v1/history")
    def api_history(request: Request, q: str = "") -> dict[str, Any]:
        page = api.page_number(request)
        rows, total = store.ended(db, q.strip(), page)
        return api.paged([board.past(r) for r in rows], page, total, store.PER_PAGE)

    @app.get("/api/v1/noisiest")
    def api_noisiest() -> dict[str, Any]:
        return {"items": board.noisiest(db)}

    @app.get("/api/v1/alerts/{number}")
    def api_alert(number: str = Fingerprint) -> dict[str, Any]:
        return board.one(db, s, number)

    @app.post("/api/v1/alerts/{number}/silence", dependencies=ours)
    def api_silence(number: str = Fingerprint, hours: int = Body(embed=True)) -> dict[str, Any]:
        return board.silence(db, s, number, hours)

    @app.post("/api/v1/alerts/{number}/silences", dependencies=ours)
    def api_silence_by(
        number: str = Fingerprint,
        labels: list[str] = Body(),
        ends_at: AwareDatetime = Body(),
        comment: str = Body("", max_length=200),
        expected: dict[str, str] | None = Body(None),
    ) -> dict[str, str]:
        board.silence_by(db, s, number, labels, ends_at, comment, expected=expected)
        # no list: a read that failed here would pass for a silence not made, and be sent again
        return {"result": "silenced"}

    @app.delete("/api/v1/alerts/{number}/silence", dependencies=ours)
    def api_end(number: str = Fingerprint) -> dict[str, Any]:
        return board.end_silence(db, s, number)

    @app.get("/api/v1/silences")
    def api_silences() -> dict[str, Any]:
        return board.silences(db, s)

    @app.delete("/api/v1/silences/{number}", dependencies=ours)
    def api_end_any(number: str = SilenceId) -> dict[str, Any]:
        return board.end_any(db, s, number)

    @app.post("/hooks/alertmanager", dependencies=ours)
    def hook(group: dict[str, Any] = Body()) -> dict[str, str]:
        """Alertmanager tries again on a 5xx and counts the failure in its own metrics, so a
        notification that reached no phone is never answered as delivered."""
        answer = board.tell(db, s, group)
        if answer != "sent":
            raise api.Problem(503, "No phone took it" if answer == "off" else answer)
        return {"result": answer}

    pages.errors(app, tpl, version=c.version)
    reports.mount(
        app,
        tpl,
        db,
        c.timezone,
        s.watchdog,
        context=lambda _request: {
            "nav": "reports",
            "version": c.version,
            "sign_out_url": c.sign_out_url,
        },
    )
    pages.notifications_page(app, tpl, db=db)
    api.mount(app, name="klaxon", version=c.version, db=db, ledger=False, common=c)

    def read_at() -> float:
        at = pages.moment(store.last_read(db))
        return at.timestamp() if at else 0.0

    metrics.mount(
        app,
        "klaxon",
        c.version,
        read_at,
        what="When Alertmanager last answered.",
        db=db,
    )
    if start_reading:
        board.start(db, s)
    return app
