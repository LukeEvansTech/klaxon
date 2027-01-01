"""The Reports page's figures, as the sections ``fieldkit.reports`` draws and the phone reads.

Every figure counts firings: an alert that clears and fires again is counted again, in the month,
week and hour it began. Prometheus's own machinery never reaches the history (``board._shown``
keeps a severity of ``none`` out, the Watchdog with it); it is left out here as well, by that
severity and by the Watchdog's name. Whether an alert was silenced or sent to nobody is not kept,
so those are counted with the rest."""

from __future__ import annotations

import collections
import datetime as dt
import sqlite3
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from fieldkit import pages
from fieldkit import reports as fk
from fieldkit.db import DB

from . import words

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
NOTHING = "Nothing has fired yet."


class Firing(NamedTuple):
    day: dt.date  # the day and the hour it began, in the app's zone
    hour: int
    seconds: int  # to its end, or to the last read that saw it
    open: bool
    name: str
    which: str
    severity: str


def firings(con: sqlite3.Connection, zone: ZoneInfo, watchdog: str) -> list[Firing]:
    """Every firing kept, read once: each section counts these, so they all agree."""
    rows = con.execute(
        "SELECT started, ended IS NULL AS open, name, which,"
        " unixepoch(COALESCE(ended, seen)) - unixepoch(started) AS seconds,"
        " COALESCE(json_extract(labels, '$.severity'), '') AS severity"
        " FROM firings WHERE name <> ?",
        (watchdog,),
    )
    out = []
    for r in rows:
        if r["severity"] == "none":
            continue
        began = dt.datetime.fromisoformat(r["started"]).astimezone(zone)
        # two servers can disagree on the start by seconds, and put it after the end
        took = max(0, r["seconds"] or 0)
        kept = (r["name"], r["which"], str(r["severity"]))
        out.append(Firing(began.date(), began.hour, took, bool(r["open"]), *kept))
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


def storm(some: list[Firing], of: str = "them") -> str:
    """The sentence a note ends with when one rule on one day is a third or more of what its
    section counts: without it a single storm reads as the usual pattern. Not when those are from
    under a week, where one day is most of them whatever happened."""
    if not some:
        return ""
    (name, day), n = collections.Counter((f.name, f.day) for f in some).most_common(1)[0]
    days = [f.day for f in some]
    if n < STORM or n * 3 < len(some) or max(days) - min(days) < dt.timedelta(days=6):
        return ""
    return f" {n:,} of {of} were one rule, {name}, on {dmy(day)}."


def months(every: list[Firing], today: dt.date) -> dict[str, Any]:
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

    note = f"{today:%B} so far against the whole of {before:%B}, by the month an alert began."
    note += " An alert that fires again is counted again."
    first = min((f.day for f in every), default=today)
    if first > before.replace(day=1):
        note += f" The history begins on {dmy(first)}."
    note += storm(theirs, f"{before:%B}'s alerts") + storm(mine, f"{today:%B}'s alerts")
    some = mine or theirs
    labels = ["Alerts", "Rules", "Time firing in all", "Longest"]
    return fk.stats(
        "This month against last",
        [
            (label, this, f"{last} last month")
            for label, this, last in zip(labels, figures(mine), figures(theirs))
            if some
        ],
        note=note if some else "",
        empty="No alert began this month or last.",
    )


def weekly(every: list[Firing], today: dt.date) -> dict[str, Any]:
    """Alerts begun in each whole week. Only the weeks drawn are handed over, and the first
    firing of all: it says whether counting began before the chart does."""
    cutoff = today - dt.timedelta(weeks=WEEKS + 2)
    days = [f.day for f in every if f.day >= cutoff]
    first = min((f.day for f in every), default=today)
    if first < cutoff:
        days.append(first)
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
        one["note"] = note + storm([f for f in every if start <= f.day < end])
    return one


def breaks(every: list[Firing], since: str) -> dict[str, Any]:
    """The things alerts were about most often, and how long those fired in all."""
    named = [f for f in every if f.which]
    fired = collections.Counter(f.which for f in named)
    took: collections.Counter[str] = collections.Counter()
    for f in named:
        took[f.which] += f.seconds
    top = sorted(fired, key=lambda w: (-fired[w], -took[w], w))[:TOP]
    note = f"The device, app or node named by {alerts(len(named))} {since}: the top {len(top)}"
    note += f" of {len(fired):,}, with how long each one's alerts fired in all." + storm(named)
    if len(named) < len(every):
        note += f" {len(every) - len(named):,} more did not name one."
    return fk.bars(
        "What breaks most",
        [(w, fired[w], f"{alerts(fired[w])} · {length(took[w])}") for w in top],
        note=note if top else "",
        empty="No alert has named what it is about yet." if every else NOTHING,
    )


def lasted(every: list[Firing], since: str) -> dict[str, Any]:
    """How long an alert fired, from those that have an end."""
    over = [f for f in every if not f.open]
    counted = fk.bands((f.seconds / 60 for f in over), LASTED)
    note = f"The {alerts(len(over))} {since} that cleared." + storm(over)
    still = len(every) - len(over)
    if still:
        note += f" {still:,} more {'is' if still == 1 else 'are'} still firing."
    return fk.bars(
        "How long alerts last",
        [(said, n) for said, (_, n) in zip(LASTED_SAID, counted)],
        note=note if over else "",
        empty="No alert has cleared yet." if every else NOTHING,
    )


def hours(every: list[Firing], since: str, tz: str) -> dict[str, Any]:
    """The hour of the day alerts began in, every hour a bar, in the app's own zone."""
    began = collections.Counter(f.hour for f in every)
    note = f"The hour each of {alerts(len(every))} {since} began, in {tz} time."
    return fk.bars(
        "When alerts fire",
        [(f"{hour:02}:00", began[hour]) for hour in range(24) if every],
        note=note + storm(every) if every else "",
        empty=NOTHING,
    )


def severities(every: list[Firing], since: str) -> dict[str, Any]:
    """How many alerts of each severity, the worst first and then the commonest."""
    fired = collections.Counter(f.severity for f in every)
    rows = []
    for raw in sorted(fired, key=lambda s: (words.rank({"severity": s}), -fired[s], s)):
        word, tone = words.severity({"severity": raw})
        rows.append((word if raw else "No severity", fired[raw], "", tone))
    return fk.bars(
        "By severity",
        rows,
        note=f"All {alerts(len(every))} {since}." + storm(every) if every else "",
        empty=NOTHING,
    )


def build(
    con: sqlite3.Connection, *, tz: str = "UTC", watchdog: str = "", now: dt.datetime | None = None
) -> list[dict[str, Any]]:
    """Every section, the most telling first, from one read on the connection ``mount`` gives.
    ``now`` is for a test that must not hang on the clock."""
    zone = ZoneInfo(tz)
    today = (now or dt.datetime.now(dt.timezone.utc)).astimezone(zone).date()
    every = firings(con, zone, watchdog)
    since = f"since {dmy(min(f.day for f in every))}" if every else ""
    return [
        months(every, today),
        weekly(every, today),
        breaks(every, since),
        lasted(every, since),
        hours(every, since, tz),
        severities(every, since),
    ]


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
