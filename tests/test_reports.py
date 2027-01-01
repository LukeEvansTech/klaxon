"""The Reports page: each section's figures on a small invented history, and its empty words.
``tests/fixtures/phone/reports.json`` is the phone's exact answer to the same history; every rule
and device here is made up.

``python -m pytest tests/test_reports.py --write-fixtures`` writes it again; format it with
Prettier afterwards."""

import datetime as dt
import functools
import itertools
import json
from pathlib import Path

from klaxon import reports
from klaxon.alertmanager import stamp

FIXTURES = Path(__file__).parent / "fixtures" / "phone"
NOW = dt.datetime(2026, 7, 15, 12, tzinfo=dt.timezone.utc)  # a Wednesday, 13:00 in London
TZ = "Europe/London"
_IDS = itertools.count(1)
HISTORY = [  # rule, what it is about, began (UTC), minutes it lasted, severity
    (
        "DeviceOffline",
        "Hallway lamp",
        "2026-06-09T08:00:00Z",
        3,
        "warning",
    ),  # the first: a part week
    ("DeviceOffline", "Hallway lamp", "2026-06-16T08:10:00Z", 10, "warning"),
    ("BackupTargetFull", "vault-02.example", "2026-06-17T22:30:00Z", 120, "critical"),
    ("TunnelDown", "branch-office", "2026-06-23T09:00:00Z", 0.75, "critical"),
    # June in UTC, and half past midnight on 1 July in London
    ("DeviceOffline", "Garage heater", "2026-06-30T23:30:00Z", 20, "warning"),
    ("DeviceOffline", "Hallway lamp", "2026-07-02T08:05:00Z", 4, "warning"),
    ("CertificateExpiring", "shop.example", "2026-07-07T08:20:00Z", 3 * 24 * 60, "warning"),
    ("RegistryLimitNear", "", "2026-07-08T13:00:00Z", 30, "info"),  # about nothing by name
    ("LegacyCheck", "press-01", "2026-07-14T10:00:00Z", None, ""),  # still firing, no severity
    # never counted: Prometheus's own by its severity, and the always-firing alert by its name
    ("InfoInhibitor", "", "2026-06-01T00:00:00Z", None, "none"),
    ("Watchdog", "", "2026-07-01T00:00:00Z", None, "info"),
]
SINCE = "since 9 Jun 2026"


def fired(db, name, which, began, minutes, severity):
    """One firing as the history keeps it, last seen as it ended; with no minutes it is open,
    and was seen just now."""
    seen = stamp(NOW - dt.timedelta(seconds=30))
    over = None
    if minutes is not None:
        seen = over = stamp(dt.datetime.fromisoformat(began) + dt.timedelta(minutes=minutes))
    labels = {"alertname": name} | ({"severity": severity} if severity else {})
    db.run(
        "INSERT INTO firings (fingerprint, started, seen, ended, name, which, labels,"
        " annotations, search, source) VALUES (?, ?, ?, ?, ?, ?, ?, '{}', '', '')",
        *(f"{next(_IDS):016x}", began, seen, over, name, which, json.dumps(labels)),
    )


def seeded(app, history=None):
    """The history, read without a break since its first firing and a moment ago."""
    for one in HISTORY if history is None else history:
        fired(app.db, *one)
    app.db.put("read", stamp(NOW - dt.timedelta(seconds=30)))
    return app.db


def built(db, now=NOW):
    with db.tx() as con:
        return reports.build(con, tz=TZ, watchdog="Watchdog", now=now)


def section(db, title):
    return next(s for s in built(db) if s["title"] == title)


def drawn(one):
    """What a section has to draw, whatever its kind."""
    if one["kind"] == "trend":
        return [p for panel in one["panels"] for p in panel["points"]]
    return one["items"] if one["kind"] == "stats" else one["rows"]


def said(sections):
    """Each section's note, or its empty words when it has nothing to draw."""
    return [one.get("note", one["empty"]) for one in sections]


def bars(one):
    return [(r["label"], r["value"], r["text"]) for r in one["rows"]]


def test_this_month_is_set_against_last_by_the_month_an_alert_began(app):
    one = section(seeded(app), "This month against last")
    assert one["items"] == [
        # the heater's alert began in July by London's clock
        {"label": "Alerts", "value": "5", "note": "4 last month"},
        {"label": "Rules", "value": "4", "note": "3 last month"},
        {"label": "Time firing in all", "value": "4 days 2 h", "note": "2 h 13 min last month"},
        {"label": "Longest", "value": "3 days", "note": "2 h last month"},
    ]
    assert one["note"] == (
        "July so far against the part kept of June, by the month an alert began."
        " An alert that fires again is counted again. The history begins on 9 Jun 2026."
    )


def test_a_month_before_the_history_began_is_not_a_month_with_none(app):
    one = section(seeded(app, HISTORY[5:9]), "This month against last")  # first seen on 2 July
    assert [(i["value"], i["note"]) for i in one["items"]][:2] == [
        ("4", "no history last month"),
        ("4", "no history last month"),
    ]
    assert one["note"] == (
        "July so far, by the month an alert began. An alert that fires again is counted again."
        " The history begins on 2 Jul 2026."
    )


def test_an_alert_from_before_the_history_is_kept_in_its_month(app):
    # firing since 30 June, and first read on 2 July: June has this one and is not known beyond it
    seeded(app, [("TunnelDown", "branch-office", "2026-06-30T10:00:00Z", None, "critical")])
    app.db.put("reading_since", "2026-07-02T09:00:00Z")
    one = section(app.db, "This month against last")
    assert [(i["value"], i["note"]) for i in one["items"]][:2] == [
        ("none", "1 last month"),
        ("none", "1 last month"),
    ]
    assert one["note"].endswith(
        " The history begins on 2 Jul 2026. June has only what was still firing then."
    )


def test_a_whole_month_kept_is_said_to_be_whole(app):
    seeded(app).put("reading_since", "2026-06-01T09:00:00Z")  # on the 1st is not the whole of it
    assert " against the part kept of June," in section(app.db, "This month against last")["note"]
    app.db.put("reading_since", "2026-05-31T09:00:00Z")
    note = section(app.db, "This month against last")["note"]
    assert note == (
        "July so far against June, by the month an alert began."
        " An alert that fires again is counted again."
    )


def test_the_history_goes_back_no_further_than_what_is_kept(app):
    seeded(app).put("reading_since", "2024-01-01T00:00:00Z")  # read without a break for years
    assert section(app.db, "By severity")["note"] == "All 9 alerts since 15 Jul 2025."


def test_a_month_with_no_alert_says_none(app):
    one = section(seeded(app, HISTORY[:2]), "This month against last")
    assert [(i["value"], i["note"]) for i in one["items"]] == [
        ("none", "2 last month"),
        ("none", "1 last month"),
        ("none", "13 min last month"),
        ("none", "10 min last month"),
    ]


def test_alerts_are_counted_in_whole_weeks_in_the_apps_zone(app):
    one = section(seeded(app), "Alerts each week")
    (panel,) = one["panels"]
    assert [(p["at"], p["value"]) for p in panel["points"]] == [
        ("2026-06-15", 2.0),  # the week the history begins in is a part week, and left out
        ("2026-06-22", 1.0),
        ("2026-06-29", 2.0),
        ("2026-07-06", 2.0),  # and so is the week in progress
    ]
    assert panel["points"][0]["label"] == "Week of 15 Jun 2026 · 2 alerts"
    assert panel["sentence"] == (
        "2 alerts in the last whole week, against a median of 2 a week over the 3 weeks before."
    )
    assert one["note"] == (
        "Whole weeks, Monday to Sunday, by when an alert began."
        " A week Alertmanager could not be read in looks like a quiet one."
    )


def test_a_history_older_than_the_chart_starts_it_twelve_weeks_back(app):
    old = [("DeviceOffline", "Hallway lamp", "2025-09-01T08:00:00Z", 5, "warning")]
    (panel,) = section(seeded(app, old + HISTORY), "Alerts each week")["panels"]
    assert [p["at"] for p in panel["points"]][:2] == ["2026-04-20", "2026-04-27"]
    assert [p["value"] for p in panel["points"]] == [0.0] * 7 + [1.0, 2.0, 1.0, 2.0, 2.0]


def test_the_history_begins_at_its_first_sighting_and_not_at_the_oldest_start(app):
    # firing since April when Alertmanager was first read, and last seen on 24 June
    old = [("TunnelDown", "branch-office", "2026-04-01T08:00:00Z", 84 * 24 * 60, "critical")]
    sections = built(seeded(app, old + HISTORY[5:9]))
    (panel,) = sections[1]["panels"]
    # no run of empty weeks back to April: nobody was reading then
    assert [(p["at"], p["value"]) for p in panel["points"]] == [
        ("2026-06-29", 1.0),
        ("2026-07-06", 2.0),
    ]
    assert sections[0]["note"].endswith(" The history begins on 24 Jun 2026.")
    assert " against the part kept of June," in sections[0]["note"]
    assert sections[5]["note"] == "All 5 alerts since 24 Jun 2026."


def test_an_alert_still_firing_does_not_move_the_start_of_the_history(app):
    # its last sighting is a moment ago, but reading has gone on unbroken since 1 June
    seeded(app, HISTORY[8:9]).put("reading_since", "2026-06-01T09:00:00Z")
    sections = built(app.db)
    assert [p["value"] for p in sections[1]["panels"][0]["points"]] == [0.0] * 5
    assert sections[5]["note"] == "All 1 alert since 1 Jun 2026."


def test_the_figures_stop_at_the_last_good_read(app):
    seeded(app, HISTORY[:3]).put("read", "2026-06-27T10:00:00Z")
    sections = built(app.db)  # asked for on 15 July, weeks after the last answer
    assert sections[0]["note"].startswith("June so far, by the month an alert began.")
    assert [i["value"] for i in sections[0]["items"]][:2] == ["3", "2"]
    # the weeks since are not drawn as quiet ones: the last whole week is the one before the read
    assert [p["at"] for p in sections[1]["panels"][0]["points"]] == ["2026-06-15"]
    said = " Alertmanager was last read on 27 Jun 2026 at 11:00: what has fired since is not known."
    assert [one["note"].endswith(said) for one in sections] == [True] * 6
    app.db.run("DELETE FROM firings")  # and with no alert kept, that is not an all-clear either
    sections = built(app.db)
    assert [one["empty"].endswith(said) for one in sections] == [True] * 6
    assert sections[1]["panels"][0]["emptyText"] == sections[1]["empty"]


def test_a_firing_from_after_the_last_good_read_waits_for_its_own(app):
    seeded(app).put("read", "2026-07-08T12:59:00Z")  # a read still being written, or a fast clock
    assert section(app.db, "By severity")["note"].startswith(f"All 7 alerts {SINCE}. ")


def test_a_read_is_late_by_the_time_gone_and_not_by_the_clock_on_the_wall(app):
    at = dt.datetime.fromisoformat
    seeded(app, [("DoorOpen", "Hallway", "2026-03-20T08:00:00Z", 5, "warning")])
    app.db.put("read", "2026-03-29T00:59:55Z")  # ten seconds before London's clocks go forward
    assert "last read" not in "".join(said(built(app.db, at("2026-03-29T01:00:05Z"))))
    app.db.put("read", "2026-10-25T00:15:00Z")  # 75 minutes, over the hour the clocks go back
    late = said(built(app.db, at("2026-10-25T01:30:00Z")))
    assert [" on 25 Oct 2026 at 01:15: " in words for words in late] == [True] * 6


def test_what_breaks_most_is_ranked_by_how_often_with_the_time_in_all(app):
    one = section(seeded(app), "What breaks most")
    assert bars(one) == [
        ("Hallway lamp", 3, "3 alerts · 17 min"),
        ("shop.example", 1, "1 alert · 3 days"),
        ("press-01", 1, "1 alert · 25 h 59 min"),  # still firing: up to the last read
        ("vault-02.example", 1, "1 alert · 2 h"),
        ("Garage heater", 1, "1 alert · 20 min"),
        ("branch-office", 1, "1 alert · 45 s"),
    ]
    assert one["note"] == (
        f"The device, app or node named by 8 alerts {SINCE}: the top 6 of 6, with how long each"
        " one's alerts fired in all. 1 more did not name one."
    )


def test_what_breaks_most_stops_at_ten(app):
    many = [
        ("DeviceOffline", f"Lamp {n:02}", f"2026-07-{n:02}T08:00:00Z", n, "warning")
        for n in range(1, 13)
    ]
    one = section(seeded(app, many), "What breaks most")
    assert [r["label"] for r in one["rows"]] == [f"Lamp {n:02}" for n in range(12, 2, -1)]
    assert "the top 10 of 12" in one["note"]


def test_how_long_alerts_last_counts_the_cleared_ones_in_bands(app):
    one = section(seeded(app), "How long alerts last")
    assert [(r["label"], r["value"]) for r in one["rows"]] == [
        ("Under 1 minute", 1),
        ("1 to 5 minutes", 2),
        ("5 to 15 minutes", 1),
        ("15 to 30 minutes", 1),
        ("30 to 60 minutes", 1),  # half an hour exactly is in the band that starts there
        ("1 to 6 hours", 1),
        ("6 to 24 hours", 0),
        ("24 hours or more", 1),
    ]
    assert one["note"] == f"The 8 alerts {SINCE} that cleared. 1 more has no end yet."


def test_an_end_before_the_start_is_no_time_at_all(app):
    # two servers can disagree on the start by seconds
    back = [("TunnelDown", "branch-office", "2026-07-07T09:00:00Z", -0.2, "critical")]
    one = section(seeded(app, back), "How long alerts last")
    assert (one["rows"][0]["label"], one["rows"][0]["value"]) == ("Under 1 minute", 1)
    assert section(app.db, "This month against last")["items"][3]["value"] == "0 s"


def test_when_alerts_fire_is_every_hour_of_the_day_in_the_apps_zone(app):
    one = section(seeded(app), "When alerts fire")
    assert [r["label"] for r in one["rows"]] == [f"{hour:02}:00" for hour in range(24)]
    assert {r["label"]: r["value"] for r in one["rows"] if r["value"]} == {
        "00:00": 1,  # 23:30 in UTC
        "09:00": 4,
        "10:00": 1,
        "11:00": 1,
        "14:00": 1,
        "23:00": 1,
    }
    assert one["note"] == f"The hour each of 9 alerts {SINCE} began, in Europe/London time."


def test_severities_worded_the_same_are_one_bar(app):
    odd = [
        ("DoorOpen", "Hallway", f"2026-07-0{n}T08:00:00Z", 5, severity)
        for n, severity in enumerate(("Warning", "warning", "WARNING", "page"), 1)
    ]
    one = section(seeded(app, odd), "By severity")
    assert [(r["label"], r["value"], r.get("tone")) for r in one["rows"]] == [
        ("Warning", 3, "warn"),
        ("Page", 1, None),
    ]


def test_severities_are_worst_first_and_a_missing_one_says_so(app):
    one = section(seeded(app), "By severity")
    assert [(r["label"], r["value"], r.get("tone")) for r in one["rows"]] == [
        ("Critical", 2, "bad"),
        ("Warning", 5, "warn"),
        ("Info", 1, None),
        ("No severity", 1, None),
    ]
    assert one["note"] == f"All 9 alerts {SINCE}."


STORM = [
    ("VolumeErrors", "exporter-0", f"2026-07-0{1 + n // 12}T06:{n:02}:00Z", 15, "critical")
    for n in range(21)  # 12 on 1 July and 9 the day after
]


def test_a_storm_is_named_in_every_note_it_shapes(app):
    sections = built(seeded(app, HISTORY[1:2] + STORM + HISTORY[5:9]))
    said = "were one rule, VolumeErrors, on 1 Jul 2026."
    assert sections[0]["note"].endswith(f" 12 of July's alerts {said}")
    assert [f" 12 of them {said}" in one["note"] for one in sections[1:]] == [True] * 5
    # what a section leaves out comes last, so "them" is what it counts
    assert sections[2]["note"].endswith(f"{said} 1 more did not name one.")
    assert sections[3]["note"].endswith(f"{said} 1 more has no end yet.")


def test_nine_in_a_day_is_no_storm_and_nor_is_a_day_of_a_short_history(app):
    sections = built(seeded(app, HISTORY[1:2] + STORM[12:]))
    assert "one rule" not in "".join(one.get("note", "") for one in sections)
    app.db.run("DELETE FROM firings")
    # a history five days old: one busy day is most of it whatever happened
    sections = built(seeded(app, STORM), now=dt.datetime(2026, 7, 5, 12, tzinfo=dt.timezone.utc))
    assert "one rule" not in "".join(one.get("note", "") for one in sections)


def test_a_storm_alone_in_quiet_weeks_is_still_named(app):
    sections = built(seeded(app, HISTORY[:1] + STORM[:12]))  # nothing else since 1 July
    said = " 12 of them were one rule, VolumeErrors, on 1 Jul 2026."
    assert sections[0]["note"].endswith(
        " 12 of July's alerts were one rule, VolumeErrors, on 1 Jul 2026."
    )
    assert [said in one["note"] for one in sections[1:]] == [True] * 5


def test_each_note_judges_what_its_own_section_counts(app):
    quiet = [
        (rule, "Hallway lamp", f"2026-06-{day:02}T08:00:00Z", 5, "warning")
        for rule in ("DeviceOffline", "DoorOpen")
        for day in range(1, 19)
    ]
    sections = built(seeded(app, quiet + STORM[:12]))
    # all of July and a third of the weeks drawn, but a quarter of the whole history
    assert ["one rule" in one["note"] for one in sections] == [True, True] + [False] * 4


def test_the_watchdog_and_prometheus_own_alerts_are_in_no_count(app):
    sections = built(seeded(app, HISTORY[9:]))
    assert [drawn(one) for one in sections] == [[]] * 6


def test_an_empty_history_says_so_in_every_section(app):
    sections = built(seeded(app, []))
    assert [drawn(one) for one in sections] == [[]] * 6
    assert not any("note" in one for one in sections)
    page = app.web.get("/reports")
    assert page.status_code == 200
    for one in sections:
        assert one["empty"] != "Nothing to show yet." and one["empty"] in page.text
        assert "read" not in one["empty"]


def test_a_history_never_read_is_no_all_clear(app):
    app.db.put("reading_since", "2026-06-01T09:00:00Z")  # a first read that was not kept
    sections = built(app.db)
    assert [drawn(one) for one in sections] == [[]] * 6  # and no run of quiet weeks since
    said = " Alertmanager has not been read yet."
    assert [one["empty"].endswith(said) for one in sections] == [True] * 6
    assert app.web.get("/reports").text.count(said.strip()) == 6


def test_the_page_has_its_tab_and_the_phone_is_sent_the_same_sections(app, request, monkeypatch):
    seeded(app)
    monkeypatch.setattr(reports, "build", functools.partial(reports.build, now=NOW))
    page = app.web.get("/reports")
    assert page.status_code == 200
    assert page.text.index('href="/noisiest"') < page.text.index('href="/reports"')
    assert page.text.index('href="/reports"') < page.text.index('href="/notifications"')
    marked = page.text[page.text.index('aria-current="page"') - 80 :][:200]
    assert "/reports" in marked
    assert "3 alerts · 17 min" in page.text and "4 days 2 h" in page.text
    sent = app.web.get("/api/v1/reports").json()
    assert dt.datetime.fromisoformat(sent["generated"])
    assert sent["sections"] == built(app.db)
    got = sent | {"generated": "2026-07-15T12:00:00Z"}
    kept = FIXTURES / "reports.json"
    if request.config.getoption("--write-fixtures"):
        kept.write_text(json.dumps(got, indent=2) + "\n")
    assert got == json.loads(kept.read_text()), "reports.json: rerun with --write-fixtures"
