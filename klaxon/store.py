"""The history: each time an alert fired, from when to when. Alertmanager forgets an alert minutes
after it clears, so every read of it is kept here."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
from typing import Any

from fieldkit import find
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
CREATE INDEX IF NOT EXISTS firings_ended ON firings (ended DESC, started DESC, fingerprint)
    WHERE ended IS NOT NULL;
CREATE VIRTUAL TABLE IF NOT EXISTS firings_words
    USING fts5(search, content='firings', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS firings_added AFTER INSERT ON firings BEGIN
    INSERT INTO firings_words (rowid, search) VALUES (new.rowid, new.search);
END;
CREATE TRIGGER IF NOT EXISTS firings_dropped AFTER DELETE ON firings BEGIN
    INSERT INTO firings_words (firings_words, rowid, search)
        VALUES ('delete', old.rowid, old.search);
END;
CREATE TRIGGER IF NOT EXISTS firings_reworded AFTER UPDATE OF search ON firings
WHEN old.search <> new.search BEGIN
    INSERT INTO firings_words (firings_words, rowid, search)
        VALUES ('delete', old.rowid, old.search);
    INSERT INTO firings_words (rowid, search) VALUES (new.rowid, new.search);
END;
"""
PER_PAGE = 50
# An Alertmanager that restarts knows nothing until Prometheus next tells it, about a minute.
GONE_AFTER = dt.timedelta(minutes=3)
GAP = dt.timedelta(seconds=90)  # between two reads of one unbroken run; config keeps reads closer
KEEP = dt.timedelta(days=365)
_RECORDING = threading.Lock()
NOISIEST = 20


def _fold_history(text: str) -> str:
    """Fold a whole firing in pieces, keeping words that cross a boundary together."""
    size = find.MAX_FOLD
    if len(text) <= size:
        return find.fold(text)
    # Give contextual lowercase forms such as Greek sigma the whole word.
    text = text.lower()
    return "".join(find.fold(text[i : i + size]) for i in range(0, len(text), size))


def _migrate_search(search: str, labels: str, annotations: str) -> str:
    """Match saved prefixes against the original values and the folded index."""
    size = find.MAX_FOLD
    if len(search) == size or len(labels) + len(annotations) > size:
        values = [*json.loads(labels).values(), *json.loads(annotations).values()]
        whole = " ".join(values)
        # Folding can expand or contract text. A prefix can come from either side
        # of that conversion, including an index folded again on startup.
        prefix = find.fold(whole)
        folded = _fold_history(whole)
        if search in (prefix, prefix[:size], folded[:size]):
            return folded
    return _fold_history(search)


def migrate(c: sqlite3.Connection) -> None:
    """Make the search index when it does not match the table: a copied database may have other row
    numbers, and one from before 0.5 has no index and words not folded. Otherwise nothing is
    written, so a full disk does not stop the start."""
    c.create_function("history_text", 3, _migrate_search, deterministic=True)
    try:
        c.execute("INSERT INTO firings_words (firings_words, rank) VALUES ('integrity-check', 1)")
    except sqlite3.DatabaseError:
        c.execute("INSERT INTO firings_words (firings_words) VALUES ('rebuild')")
    c.execute(
        "UPDATE firings SET search = history_text(search, labels, annotations)"
        " WHERE search <> history_text(search, labels, annotations)"
    )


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
                "DELETE FROM firings WHERE fingerprint = ? AND ended IS NULL AND started > ?",
                (a["fingerprint"], started),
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
                    _fold_history(" ".join([*labels.values(), *a["annotations"].values()])),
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


def occurrence(db: DB, fingerprint: str, started: str) -> dict[str, Any] | None:
    """Exactly the cleared firing the person selected, even if the same rule fired again."""
    row = db.one(
        "SELECT * FROM firings WHERE fingerprint = ? AND started = ? AND ended IS NOT NULL",
        fingerprint,
        started,
    )
    return _whole(row) if row else None


def ended(db: DB, q: str, page: int) -> tuple[list[dict[str, Any]], int]:
    """One page of what has cleared, the last to clear first, and how many match in all."""
    where = "ended IS NOT NULL"
    args: list[Any] = []
    if asked := find.fold(q).split():
        # The stored text is already folded. Match even short words beyond the first piece.
        where += (
            " AND NOT EXISTS (SELECT 1 FROM json_each(?)"
            " WHERE instr(firings.search, value) = 0)"
        )
        args.append(json.dumps(asked))
        # The index holds three letters in a row, so a shorter word narrows nothing by itself.
        if long := [w for w in asked if len(w) > 2 and w.isprintable()]:
            where += " AND rowid IN (SELECT rowid FROM firings_words WHERE firings_words MATCH ?)"
            args.append(" ".join('"' + w.replace('"', '""') + '"' for w in long))
    total = db.one(f"SELECT COUNT(*) AS n FROM firings WHERE {where}", *args)["n"]  # nosec B608
    rows = db.all(
        f"SELECT * FROM firings WHERE {where}"  # nosec B608 - constants
        " ORDER BY ended DESC, started DESC, fingerprint LIMIT ? OFFSET ?",
        *args,
        PER_PAGE,
        (page - 1) * PER_PAGE,
    )
    return [_whole(r) for r in rows], total


def noisiest(db: DB) -> list[dict[str, Any]]:
    """The rules that fired most often in all that is kept, with how long they fired in all."""
    rows = db.all(
        "SELECT name, COUNT(*) AS fired, MAX(started) AS last_at,"
        " SUM(unixepoch(COALESCE(ended, seen)) - unixepoch(started)) AS seconds"
        " FROM firings GROUP BY name ORDER BY fired DESC, seconds DESC, name LIMIT ?",
        NOISIEST,
    )
    return [dict(r) for r in rows]


def _whole(row: Any) -> dict[str, Any]:
    return {
        **dict(row),
        "labels": json.loads(row["labels"]),
        "annotations": json.loads(row["annotations"]),
    }
