"""The history: each time an alert fired, from when to when. Alertmanager forgets an alert minutes
after it clears, so every read of it is kept here."""

from __future__ import annotations

import datetime as dt
import json
import threading
from typing import Any

from fieldkit.db import DB

from . import alertmanager, words

SCHEMA = """
CREATE TABLE IF NOT EXISTS firings (
    fingerprint TEXT NOT NULL,
    started TEXT NOT NULL,
    seen TEXT NOT NULL,
    ended TEXT,
    name TEXT NOT NULL,
    which TEXT NOT NULL,
    labels TEXT NOT NULL,
    annotations TEXT NOT NULL,
    search TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (fingerprint, started)
);
CREATE INDEX IF NOT EXISTS firings_started ON firings (started DESC);
"""
PER_PAGE = 50
# An Alertmanager that restarts knows nothing until Prometheus next tells it, about a minute.
GONE_AFTER = dt.timedelta(minutes=3)
GAP = dt.timedelta(seconds=90)  # between two reads of one unbroken run; config keeps reads closer
KEEP = dt.timedelta(days=365)
_RECORDING = threading.Lock()


def record(db: DB, alerts: list[dict[str, Any]], now: str) -> None:
    """Keep one good read, one at a time: the loop's and a page's can arrive together. After an
    outage one would else take the other's word that reading is unbroken, with a start from before
    the outage, and end every alert it does not have."""
    with _RECORDING:
        _record(db, alerts, now)


def _record(db: DB, alerts: list[dict[str, Any]], now: str) -> None:
    """An alert missing for ``GONE_AFTER`` of unbroken reads ended when it was
    last seen; one that comes back with the same start was never gone."""
    at = dt.datetime.fromisoformat(now)
    gone = alertmanager.stamp(at - GONE_AFTER)
    since = str(db.get("reading_since", ""))
    if not since or last_read(db) < alertmanager.stamp(
        at - GAP
    ):  # time nobody was reading says nothing about an alert
        since = now
        db.put("reading_since", since)
    with db.tx() as c:
        for a in alerts:
            labels, started = a["labels"], alertmanager.stamp(a["startsAt"])
            # two Prometheus servers can disagree on the start, and Alertmanager keeps the earliest
            c.execute(
                "UPDATE OR REPLACE firings SET started = ?1"
                " WHERE fingerprint = ?2 AND ended IS NULL AND started > ?1",
                (started, a["fingerprint"]),
            )
            c.execute(
                "INSERT INTO firings"
                " (fingerprint, started, seen, name, which, labels, annotations, search,"
                " source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (fingerprint, started) DO UPDATE SET seen = excluded.seen,"
                " annotations = excluded.annotations, search = excluded.search, ended = NULL",
                (
                    a["fingerprint"],
                    started,
                    now,
                    labels.get("alertname", "Alert"),
                    words.which(labels),
                    json.dumps(labels),
                    json.dumps(a["annotations"]),
                    " ".join([*labels.values(), *a["annotations"].values()]),
                    a.get("generatorURL", ""),
                ),
            )
        if since <= gone:
            c.execute("UPDATE firings SET ended = seen WHERE ended IS NULL AND seen < ?", (gone,))
        c.execute("DELETE FROM firings WHERE ended < ?", (alertmanager.stamp(at - KEEP),))
    db.put("read", now)


def clear(db: DB, fingerprint: str, ended: str) -> None:
    """Alertmanager itself said this one has cleared, so there is no need to wait and see. An
    earlier firing still open ends as any other that went missing."""
    db.run(
        "UPDATE firings SET ended = ?1 WHERE fingerprint = ?2 AND started ="
        " (SELECT max(started) FROM firings"
        " WHERE fingerprint = ?2 AND ended IS NULL AND started <= ?1)",
        ended,
        fingerprint,
    )


def last_read(db: DB) -> str:
    return str(db.get("read", ""))


def latest(db: DB, fingerprint: str) -> dict[str, Any] | None:
    row = db.one(
        "SELECT * FROM firings WHERE fingerprint = ? ORDER BY started DESC LIMIT 1", fingerprint
    )
    return _whole(row) if row else None


def ended(db: DB, q: str, page: int) -> tuple[list[dict[str, Any]], int]:
    """One page of what has cleared, the last to clear first, and how many match in all."""
    where = "ended IS NOT NULL AND found(?, search)"
    total = db.one(f"SELECT COUNT(*) AS n FROM firings WHERE {where}", q)["n"]  # nosec B608
    rows = db.all(
        f"SELECT * FROM firings WHERE {where}"  # nosec B608 - a constant
        " ORDER BY ended DESC, started DESC, fingerprint LIMIT ? OFFSET ?",
        q,
        PER_PAGE,
        (page - 1) * PER_PAGE,
    )
    return [_whole(r) for r in rows], total


def _whole(row: Any) -> dict[str, Any]:
    return {
        **dict(row),
        "labels": json.loads(row["labels"]),
        "annotations": json.loads(row["annotations"]),
    }
