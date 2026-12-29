"""What is wrong now, from one live read, in the words the page and the phone both show."""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import threading
from collections.abc import Callable
from functools import partial
from typing import Any

from fieldkit import api, net, notify, pages
from fieldkit.db import DB
from fieldkit.db import fingerprint as digest

from . import alertmanager, store, words
from .alertmanager import HOURS
from .config import Settings

log = logging.getLogger(__name__)
UNREAD = "Alertmanager did not answer, so what is firing now is not known."
LONGEST = dt.timedelta(days=365)  # a mistyped year must not hide an alert for good
_SILENCING = threading.Lock()
UNREAD_SILENCES = "Alertmanager did not answer, so what is silenced now is not known."


class Unread(api.Problem):
    """Alertmanager could not be read: never shown as nothing firing."""

    def __init__(self, said: str = UNREAD) -> None:
        super().__init__(502, said)


def _read(db: DB, s: Settings) -> list[dict[str, Any]]:
    """Everything Alertmanager holds; the alerts a person should see are kept in the history."""
    asked: list[store.Asked] = []
    _keep(lambda: asked.append(store.ask(db)))
    try:
        found = alertmanager.alerts(s.alertmanager)
    except Exception as e:  # any failure here is the same one to the reader
        log.warning("Alertmanager not read: %s", type(e).__name__)
        raise Unread() from e
    if asked:
        shown = [a for a in found if _shown(a)]
        _keep(lambda: store.record(db, shown, alertmanager.now(), asked[0]))
    return found


def _keep(write: Callable[[], None]) -> None:
    """A history that cannot be written (a full disk) must not hide what is firing or stop an
    alert to the phone."""
    try:
        write()
    except sqlite3.Error:
        log.exception("history not written")


def _shown(a: dict[str, Any]) -> bool:
    # "none" is Prometheus's own machinery: Watchdog and InfoInhibitor
    return bool(a["labels"].get("severity") != "none")


def live(a: dict[str, Any]) -> dict[str, Any]:
    """A firing alert as it is shown. ``quiet`` is one nobody is being told about."""
    status = a["status"]
    word, tone = words.severity(a["labels"])
    silence = _silence(a)
    quiet = True
    if silence:
        word, tone = "Silenced", "plain"
    elif status["inhibitedBy"]:
        word, tone = "Covered by another alert", "plain"
    elif a["receivers"] and all(r["name"].split("/")[-1] == "null" for r in a["receivers"]):
        word, tone = f"{word}, not sent", "plain"  # routed to the receiver that does nothing
    else:
        quiet = False
    shown = {
        **_common(a["fingerprint"], a["labels"], a["annotations"], a.get("generatorURL", "")),
        "state_label": word,
        "tone": tone,
        "quiet": quiet,
        "started_at": alertmanager.stamp(a["startsAt"]),
        "ended_at": None,
        "lasted": None,
        "silence": silence,
        "silence_for": [{"hours": h, "label": text} for h, text in HOURS.items()],
    }
    return {**shown, "report": words.report(shown)}


def past(row: dict[str, Any]) -> dict[str, Any]:
    """An alert from the history. One with no end has only gone missing: Alertmanager restarted,
    or it cleared a moment ago."""
    end = row["ended"]
    took = dt.datetime.fromisoformat(end or row["seen"]) - dt.datetime.fromisoformat(row["started"])
    shown = {
        **_common(row["fingerprint"], row["labels"], row["annotations"], row["source"]),
        "state_label": "Cleared" if end else "Not reported just now",
        "tone": "ok" if end else "warn",
        "quiet": False,
        "started_at": row["started"],
        "ended_at": end,
        "lasted": pages.duration(max(0.0, took.total_seconds())) if end else None,
        "silence": None,
        "silence_for": [],
    }
    return {**shown, "report": words.report(shown)}


def _common(
    fingerprint: str, labels: dict[str, str], annotations: dict[str, str], source: str
) -> dict[str, Any]:
    word, tone = words.severity(labels)
    return {
        "id": fingerprint,
        "name": labels.get("alertname", "Alert"),
        "which": words.which(labels),
        "severity_label": word,
        "severity_tone": tone,
        "summary": annotations.get("summary", "").strip(),
        "text": words.said(annotations),
        "labels": [{"name": k, "value": v} for k, v in sorted(labels.items())],
        "link": _link(annotations),
        "runbook_url": _web(annotations.get("runbook_url", "")),
        "source_url": _web(source),
    }


def _link(annotations: dict[str, str]) -> dict[str, str] | None:
    """Where the alert is put right, such as the app it is about, if its rule says."""
    url = _web(annotations.get("link_url", ""))
    return {"name": annotations.get("link_name", "").strip() or "link", "url": url} if url else None


def _web(link: str) -> str | None:
    """The link, or none when a page could not show it: a rule's mistake must not hide the alert."""
    try:
        return pages.href(link) if link.startswith(("https://", "http://")) else None
    except ValueError:
        return None


def _silence(a: dict[str, Any]) -> dict[str, Any] | None:
    """The silence that lasts longest, or none. ``ours`` is one its page can end."""
    if not a["status"]["silencedBy"]:
        return None
    if not a["silences"]:  # it ended between the two reads
        return {"by": "", "comment": "", "ends_at": None, "ours": False}
    last = max(a["silences"], key=lambda s: alertmanager.stamp(s["endsAt"]))
    return {
        "by": last["createdBy"],
        "comment": last["comment"],
        "ends_at": alertmanager.stamp(last["endsAt"]),
        "ours": _ours(a),
    }


def _ours(a: dict[str, Any]) -> bool:
    """Every silence on it was made here for it alone. One made here by fewer of its labels covers
    other alerts too, so it is ended where that is said."""
    return all(
        held["createdBy"] == alertmanager.BY
        and a["labels"].items()
        <= {
            m["name"]: m["value"]
            for m in held["matchers"]
            if m.get("isEqual", True) and not m["isRegex"]
        }.items()
        for held in a["silences"]
    )


def now(db: DB, s: Settings) -> dict[str, Any]:
    """The whole board: what is firing, worst first and the newest of each first, then what fires
    but is told to nobody."""
    found = _read(db, s)
    shown = sorted(
        (a for a in found if _shown(a)), key=lambda a: alertmanager.stamp(a["startsAt"])
    )[::-1]
    shown.sort(key=lambda a: words.rank(a["labels"]))
    alerts = [live(a) for a in shown]
    notices = []
    if s.watchdog and all(a["labels"].get("alertname") != s.watchdog for a in found):
        notices.append(
            f"The always-on {s.watchdog} alert is missing, so Prometheus may have stopped"
            " sending alerts and this list may be incomplete."
        )
    return {
        "read_at": alertmanager.now(),
        "notices": notices,
        "firing": [a for a in alerts if not a["quiet"]],
        "quiet": [a for a in alerts if a["quiet"]],
    }


def noisiest(db: DB) -> list[dict[str, Any]]:
    """The rules that fired most often, the first most of all."""
    return [
        {
            "name": r["name"],
            "fired": r["fired"],
            "lasted": pages.duration(max(0.0, r["seconds"])),
            "last_at": r["last_at"],
        }
        for r in store.noisiest(db)
    ]


def one(db: DB, s: Settings, fingerprint: str) -> dict[str, Any]:
    """One alert: as it stands, or how it was the last time it fired."""
    for a in _read(db, s):
        if a["fingerprint"] == fingerprint:
            return live(a)
    row = store.latest(db, fingerprint)
    if row is None:
        raise api.Problem(404, "This alert is not firing and is not in the history")
    return past(row)


def silence(db: DB, s: Settings, fingerprint: str, hours: int) -> dict[str, Any]:
    if hours not in HOURS:
        raise api.Problem(422, "Silence an alert for 4 hours, 1 day or 1 week")
    a, held = _firing(db, s, fingerprint)
    if a["status"]["silencedBy"]:
        raise api.Problem(409, "This alert is already silenced")
    _write(lambda: alertmanager.silence(s.alertmanager, a, held, hours))
    return one(db, s, fingerprint)


def selected(alert: dict, names: list[str], ends: dt.datetime) -> dict[str, str]:
    """The exact matchers a review shows and a confirmed silence sends."""
    labels = {i["name"]: i["value"] for i in alert["labels"]}
    if not names:
        raise api.Problem(422, "Choose at least one label")
    if not all(labels.get(name) for name in names):
        raise api.Problem(422, "This alert does not have all of those labels")
    left = ends - dt.datetime.now(dt.timezone.utc)
    if not dt.timedelta() < left <= LONGEST:
        raise api.Problem(422, "Choose an end time within the next year")
    return {name: labels[name] for name in names}


def silence_by(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: DB,
    s: Settings,
    fingerprint: str,
    names: list[str],
    ends: dt.datetime,
    why: str,
    *,
    expected: dict[str, str] | None = None,
) -> None:
    """Silence every alert that shares the named labels of this one, which may have cleared."""
    chosen = selected(one(db, s, fingerprint), names, ends)
    if expected is not None and expected != chosen:
        raise api.Problem(409, "The labels changed. Review the selection again")
    comment = why.strip() or "Silenced from Klaxon"

    def make() -> None:
        # sent again after a lost answer: a twin would go on hiding alerts once the first is ended
        with _SILENCING:
            if not alertmanager.silenced(s.alertmanager, chosen, ends):
                alertmanager.silence_labels(s.alertmanager, chosen, ends, comment)

    _write(make)


def end_silence(db: DB, s: Settings, fingerprint: str) -> dict[str, Any]:
    """End every silence on the alert, when all were made here for it alone."""
    a, _ = _firing(db, s, fingerprint)
    if not a["silences"]:
        raise api.Problem(409, "This alert is not silenced")
    if not _ours(a):
        raise api.Problem(409, "This silence may cover other alerts. End it under Silences")
    for held in a["silences"]:
        _write(lambda held=held: alertmanager.end_silence(s.alertmanager, held["id"]))
    return one(db, s, fingerprint)


def silences(db: DB, s: Settings) -> dict[str, Any]:
    """Every silence that is on or still to start, the first to end first, and what each covers."""
    try:
        found = _read(db, s)
        held = alertmanager.silences(s.alertmanager)
    except Exception as e:  # as for the alerts: never shown as no silences
        log.warning("Silences not read: %s", type(e).__name__)
        raise Unread(UNREAD_SILENCES) from e
    items = sorted((_listed(one_held, found) for one_held in held), key=lambda i: i["ends_at"])
    return {"read_at": alertmanager.now(), "items": items}


def _listed(held: dict[str, Any], found: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": held["id"],
        "matchers": ", ".join(words.matcher(m) for m in held["matchers"]),
        "by": held["createdBy"],
        "comment": held["comment"],
        "started": held["status"]["state"] == "active",
        "starts_at": alertmanager.stamp(held["startsAt"]),
        "ends_at": alertmanager.stamp(held["endsAt"]),
        "covers": sum(held["id"] in a["status"]["silencedBy"] for a in found),
    }


def end_any(db: DB, s: Settings, silence_id: str) -> dict[str, Any]:
    """End one silence of the list, whoever made it, and answer with the others. They are not read
    again: a read that failed would pass for a silence that did not end."""
    held = silences(db, s)
    left = [i for i in held["items"] if i["id"] != silence_id]
    if len(left) == len(held["items"]):
        raise api.Problem(409, "This silence has already ended")
    _write(lambda: alertmanager.end_silence(s.alertmanager, silence_id))
    return {**held, "items": left}


def _firing(db: DB, s: Settings, fingerprint: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The alert, and everything else that fires."""
    held = _read(db, s)
    for a in held:
        if a["fingerprint"] == fingerprint:
            return a, held
    raise api.Problem(409, "This alert has already cleared")


def _write(call: Any) -> None:
    try:
        call()
    except net.RequestError as e:
        log.warning("Silence not changed: %s", type(e).__name__)
        raise api.Problem(502, "Alertmanager did not take the change. Try again") from e


def tell(db: DB, s: Settings, group: dict[str, Any]) -> str:
    """One webhook call from Alertmanager as one alert on the phone. A group that clears replaces
    the alert that said it fired."""
    for a in group["alerts"]:
        if a["status"] == "resolved":
            started, ended = (alertmanager.stamp(a[k]) for k in ("startsAt", "endsAt"))
            _keep(partial(store.clear, db, a["fingerprint"], started, ended))
    title, body, about, firing = words.notification(group)
    alone = f"alerts/{about[0]['fingerprint']}" if len(about) == 1 else ""
    worst = words.rank(about[0]["labels"])
    priority = notify.QUIET if not firing else notify.HIGH if worst == 0 else notify.NORMAL
    return notify.send(
        "",  # the phone alone: another channel's answer would hide whether a phone took it
        title,
        body,
        s.common.link(f"/{alone}"),
        "Open alert" if alone else "Open Klaxon",
        priority,
        db=db,
        common=s.common,
        open=alone or "now",
        # hashed: Apple takes 64 characters, and two groups' keys can start with the same 64
        collapse=digest(group["groupKey"], short=True),
    )


def start(db: DB, s: Settings) -> threading.Event:
    """Read for the history for as long as the process lives. Set the event to stop."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                _read(db, s)
            except Unread:
                pass  # logged where it happened
            except Exception:  # a full disk, say: the next read tries again
                log.exception("read not kept")
            stop.wait(s.every)

    threading.Thread(target=loop, name="read", daemon=True).start()
    return stop
