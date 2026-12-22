"""The history: each time an alert fired, from when to when. Alertmanager forgets an alert minutes
after it clears, so every read of it is kept here."""

from __future__ import annotations

import datetime as dt
import json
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
    source TEXT NOT NULL,
    PRIMARY KEY (fingerprint, started)
);
CREATE INDEX IF NOT EXISTS firings_started ON firings (started DESC);
"""
PER_PAGE = 50
# An Alertmanager that restarts knows nothing until Prometheus next tells it, about a minute.
GONE_AFTER = dt.timedelta(minutes=3)
KEEP = dt.timedelta(days=365)


def record(db: DB, alerts: list[dict[str, Any]], now: str) -> None:
    """Keep one good read. An alert missing for ``GONE_AFTER`` ended when it was last seen; one
    that comes back with the same start was never gone."""
    at = dt.datetime.fromisoformat(now)
    with db.tx() as c:
        for a in alerts:
            labels = a["labels"]
            c.execute(
                "INSERT INTO firings"
                " (fingerprint, started, seen, name, which, labels, annotations, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (fingerprint, started) DO UPDATE SET seen = excluded.seen,"
                " annotations = excluded.annotations, ended = NULL",
                (
                    a["fingerprint"],
                    alertmanager.stamp(a["startsAt"]),
                    now,
                    labels.get("alertname", "Alert"),
                    words.which(labels),
                    json.dumps(labels),
                    json.dumps(a["annotations"]),
                    a.get("generatorURL", ""),
                ),
            )
        c.execute(
            "UPDATE firings SET ended = seen WHERE ended IS NULL AND seen < ?",
            (alertmanager.stamp(at - GONE_AFTER),),
        )
        c.execute("DELETE FROM firings WHERE ended < ?", (alertmanager.stamp(at - KEEP),))
    db.put("read", now)


def last_read(db: DB) -> str:
    return str(db.get("read", ""))


def latest(db: DB, fingerprint: str) -> dict[str, Any] | None:
    row = db.one(
        "SELECT * FROM firings WHERE fingerprint = ? ORDER BY started DESC LIMIT 1", fingerprint
    )
    return _whole(row) if row else None


def ended(db: DB, q: str, page: int) -> tuple[list[dict[str, Any]], int]:
    """One page of what has cleared, the last to clear first, and how many match in all."""
    where = "ended IS NOT NULL AND found(?, name, which, annotations)"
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
