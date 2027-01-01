"""The Reports page's figures, as the sections ``fieldkit.reports`` draws and the phone reads.

Every figure counts firings: an alert that clears and fires again is counted again, in the month,
week and hour it began. Prometheus's own machinery never reaches the history (``board._shown``
keeps a severity of ``none`` out, the Watchdog with it); it is left out here as well, by that
severity and by the Watchdog's name. Whether an alert was silenced or sent to nobody is not kept,
so those are counted with the rest.

The history begins where reading is first known of, the earliest last sighting it holds or the
start of the unbroken reading going on now, and not at the oldest start: an alert can have fired
for months before the first read. It ends at the last good read, and every section says so when
that is over an hour ago, so a time nobody could read Alertmanager is never an all-clear. A gap
in reading that is over is kept nowhere: what fired and cleared inside it is in no count, and the
week chart says it cannot tell such a week from a quiet one."""

from __future__ import annotations

import collections
import datetime as dt
import json
import sqlite3
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from fieldkit import pages
from fieldkit import reports as fk
from fieldkit.db import DB

from . import store, words

TOP = 10  # the bars of what breaks most
WEEKS = 12
STORM = 10  # one rule's firings in one day before a note names them, when a third of the whole
# Where the bands of how long an alert lasted are cut, in minutes, and what each is called:
# ``fk.bands`` words every edge in one unit, and these run from minutes to hours.
LASTED = [1, 5, 15, 30, 60, 360, 1440]
LASTED_SAID = [
    "Under 1 minute",
    "1 to 5 minutes",
    "5 to 15 minutes",
    "15 to 30 minutes",
    "30 to 60 minutes",
    "1 to 6 hours",
    "6 to 24 hours",
    "24 hours or more",
]
NOTHING = "No alert is in the history yet."
STALE = dt.timedelta(hours=1)  # the finest figure here is by the hour


class Firing(NamedTuple):
    day: dt.date  # the day and the hour it began, in the app's zone
    hour: int
    seconds: int  # to its end, or to the last read that saw it
    seen: str  # that read, as kept
    open: bool
    name: str
    which: str
    severity: str


def firings(con: sqlite3.Connection, zone: ZoneInfo, watchdog: str, read: str) -> list[Firing]:
    """Every firing kept that began by the last good read, read once: each section counts
    these, so they all agree. One a read is still writing waits for that read's own stamp."""
    rows = con.execute(
        "SELECT started, seen, ended IS NULL AS open, name, which,"
        " unixepoch(COALESCE(ended, seen)) - unixepoch(started) AS seconds,"
        " COALESCE(json_extract(labels, '$.severity'), '') AS severity"
        " FROM firings WHERE name <> ? AND started <= ?",
        (watchdog, read),
    )
    out = []
    for r in rows:
        if r["severity"] == "none":
            continue
        began = dt.datetime.fromisoformat(r["started"]).astimezone(zone)
        # two servers can disagree on the start by seconds, and put it after the end
        took = max(0, r["seconds"] or 0)
        kept = (bool(r["open"]), r["name"], r["which"], str(r["severity"]))
        out.append(Firing(began.date(), began.hour, took, r["seen"], *kept))
    return out


def dmy(day: dt.date) -> str:
    return f"{day.day} {day:%b %Y}"


def length(seconds: float) -> str:
    """How long, in days from two of them: ``pages.duration`` alone says "11321 h"."""
    days, rest = divmod(int(seconds), 86400)
    if days < 2:
        return pages.duration(seconds)
    return f"{days:,} days" + (f" {rest // 3600} h" if rest >= 3600 else "")


def alerts(n: int) -> str:
    return pages.count(n, "alert", sep=True)


def storm(some: list[Firing], start: dt.date, end: dt.date, of: str = "them") -> str:
    """The sentence a note ends with when one rule on one day is a third or more of what its
    section counts: without it a single storm reads as the usual pattern. Not when the section
    covers under a week, ``start`` to ``end``, where one day is most of it whatever happened."""
    if not some or end - start < dt.timedelta(days=6):
        return ""
    (name, day), n = collections.Counter((f.name, f.day) for f in some).most_common(1)[0]
    if n < STORM or n * 3 < len(some):
        return ""
    return f" {n:,} of {of} were one rule, {name}, on {dmy(day)}."


def months(every: list[Firing], first: dt.date, today: dt.date) -> dict[str, Any]:
    """This month's figures, each over last month's."""
    before = today.replace(day=1) - dt.timedelta(days=1)
    mine, theirs = (
        [f for f in every if (f.day.year, f.day.month) == (at.year, at.month)]
        for at in (today, before)
    )

    def figures(some: list[Firing]) -> list[str]:
        if not some:
            return ["none"] * 4
        took = [f.seconds for f in some]
        rules = len({f.name for f in some})
        return [f"{len(some):,}", f"{rules:,}", length(sum(took)), length(max(took))]

    # What the history holds of last month: all of it, the days since it began, or only what
    # was still firing when it began after the month was over.
    whole, unseen = first < before.replace(day=1), first > before
    against = "" if unseen else f" against {'' if whole else 'the part kept of '}{before:%B}"
    note = f"{today:%B} so far{against}, by the month an alert began."
    note += " An alert that fires again is counted again."
    if not whole:
        note += f" The history begins on {dmy(first)}."
    if unseen and theirs:
        note += f" {before:%B} has only what was still firing then."
    for some, end in ((theirs, before), (mine, today)):
        note += storm(some, max(first, end.replace(day=1)), end, f"{end:%B}'s alerts")
    some = mine or theirs
    labels = ["Alerts", "Rules", "Time firing in all", "Longest"]
    return fk.stats(
        "This month against last",
        [
            (label, this, f"{last} last month" if theirs or not unseen else "no history last month")
            for label, this, last in zip(labels, figures(mine), figures(theirs))
            if some
        ],
        note=note if some else "",
        empty="No alert in the history began this month or last.",
    )


def weekly(every: list[Firing], first: dt.date, today: dt.date) -> dict[str, Any]:
    """Alerts begun in each whole week since the history began. Only the weeks drawn are handed
    over, and the day it began: the week of that day is a part week, and the chart starts after."""
    cutoff = max(first, today - dt.timedelta(weeks=WEEKS + 2))
    days = [first] + [f.day for f in every if f.day >= cutoff]
    one = fk.weekly(
        "Alerts each week",
        days,  # already days in the app's zone
        noun="alert",
        weeks=WEEKS,
        now=today,
        empty="No whole week of history yet.",
    )
    drawn = [p["at"] for panel in one["panels"] for p in panel["points"]]
    if drawn:  # a note says what the figures cover, and an empty section has none
        start = dt.date.fromisoformat(drawn[0])
        end = dt.date.fromisoformat(drawn[-1]) + dt.timedelta(weeks=1)
        note = "Whole weeks, Monday to Sunday, by when an alert began."
        note += storm([f for f in every if start <= f.day < end], start, end)
        one["note"] = note + " A week Alertmanager could not be read in looks like a quiet one."
    return one


def breaks(every: list[Firing], first: dt.date, today: dt.date) -> dict[str, Any]:
    """The things alerts were about most often, and how long those fired in all."""
    named = [f for f in every if f.which]
    fired = collections.Counter(f.which for f in named)
    took: collections.Counter[str] = collections.Counter()
    for f in named:
        took[f.which] += f.seconds
    top = sorted(fired, key=lambda w: (-fired[w], -took[w], w))[:TOP]
    note = f"The device, app or node named by {alerts(len(named))} since {dmy(first)}: the top"
    note += f" {len(top)} of {len(fired):,}, with how long each one's alerts fired in all."
    note += storm(named, first, today)
    if len(named) < len(every):
        note += f" {len(every) - len(named):,} more did not name one."
    return fk.bars(
        "What breaks most",
        [(w, fired[w], f"{alerts(fired[w])} · {length(took[w])}") for w in top],
        note=note if top else "",
        empty="No alert in the history names what it is about." if every else NOTHING,
    )


def lasted(every: list[Firing], first: dt.date, today: dt.date) -> dict[str, Any]:
    """How long an alert fired, from those that have an end. One with none is firing, or has
    only gone missing: its end is not known yet."""
    over = [f for f in every if not f.open]
    counted = fk.bands((f.seconds / 60 for f in over), LASTED)
    note = f"The {alerts(len(over))} since {dmy(first)} that cleared."
    note += storm(over, first, today)
    still = len(every) - len(over)
    if still:
        note += f" {still:,} more {'has' if still == 1 else 'have'} no end yet."
    return fk.bars(
        "How long alerts last",
        [(said, n) for said, (_, n) in zip(LASTED_SAID, counted)],
        note=note if over else "",
        empty="No alert in the history has cleared yet." if every else NOTHING,
    )


def hours(every: list[Firing], first: dt.date, today: dt.date, tz: str) -> dict[str, Any]:
    """The hour of the day alerts began in, every hour a bar, in the app's own zone."""
    began = collections.Counter(f.hour for f in every)
    note = f"The hour each of {alerts(len(every))} since {dmy(first)} began, in {tz} time."
    return fk.bars(
        "When alerts fire",
        [(f"{hour:02}:00", began[hour]) for hour in range(24) if every],
        note=note + storm(every, first, today) if every else "",
        empty=NOTHING,
    )


def severities(every: list[Firing], first: dt.date, today: dt.date) -> dict[str, Any]:
    """How many alerts of each severity, the worst first and then the commonest. Two labels
    worded the same ("warning", "Warning") are one bar, placed and toned as the worse."""
    fired: collections.Counter[str] = collections.Counter()
    placed: dict[str, tuple[int, str]] = {}
    for raw, n in collections.Counter(f.severity for f in every).items():
        word, tone = words.severity({"severity": raw}) if raw else ("No severity", "")
        fired[word] += n
        placed[word] = min(placed.get(word, (99, "")), (words.rank({"severity": raw}), tone))
    note = f"All {alerts(len(every))} since {dmy(first)}."
    return fk.bars(
        "By severity",
        [
            (word, fired[word], "", placed[word][1])
            for word in sorted(fired, key=lambda w: (placed[w][0], -fired[w], w))
        ],
        note=note + storm(every, first, today) if every else "",
        empty=NOTHING,
    )


def build(
    con: sqlite3.Connection, *, tz: str = "UTC", watchdog: str = "", now: dt.datetime | None = None
) -> list[dict[str, Any]]:
    """Every section, the most telling first, from one read on the connection ``mount`` gives.
    ``now`` is for a test that must not hang on the clock."""
    zone = ZoneInfo(tz)
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    rows = con.execute("SELECT key, value FROM kv WHERE key IN ('read', 'reading_since')")
    kept = {r["key"]: json.loads(r["value"]) for r in rows}
    # both in UTC: two times in one zone are taken apart by the clock on the wall
    known = min(now, dt.datetime.fromisoformat(kept["read"])) if kept.get("read") else None
    today = (known or now).astimezone(zone).date()
    every = firings(con, zone, watchdog, kept.get("read") or "")
    # An alert still firing was last seen a moment ago, so the reading going on now counts too:
    # once a read has been kept. Before that its start says nothing of what was read.
    began = [f.seen for f in every]
    if known and kept.get("reading_since"):
        began.append(kept["reading_since"])
    first = dt.datetime.fromisoformat(min(began)).astimezone(zone).date() if began else today
    # What cleared over a year ago is deleted, and a sighting newer than the last read kept is
    # from a read half written: the history begins inside what is kept and counted.
    first = min(max(first, today - store.KEEP), today)
    sections = [
        months(every, first, today),
        weekly(every, first, today),
        breaks(every, first, today),
        lasted(every, first, today),
        hours(every, first, today, tz),
        severities(every, first, today),
    ]
    late = ""  # a failed read is never an all-clear: the figures stop where reading did
    if known is None:
        late = "Alertmanager has not been read yet."
    elif now - known > STALE:
        at = known.astimezone(zone)
        late = f"Alertmanager was last read on {dmy(at.date())} at {at:%H:%M}:"
        late += " what has fired since is not known."
    for one in sections if late else ():
        where = "note" if "note" in one else "empty"
        one[where] = f"{one[where]} {late}"
        for panel in one.get("panels", ()):
            panel["emptyText"] = one["empty"]
    return sections


def mount(app: Any, templates: Any, db: DB, tz: str, watchdog: str, context: Any) -> None:
    """The Reports page and the phone's route. fieldkit calls ``build`` inside one read
    transaction, which in WAL holds no write back: the read every 30 seconds goes on."""
    fk.mount(
        app,
        templates,
        build=lambda con: build(con, tz=tz, watchdog=watchdog),
        db=db,
        context=context,
    )
