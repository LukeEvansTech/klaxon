"""What Klaxon promises: a failed read is never an all-clear, a notification that reached nobody is
never called delivered, and a silence covers the one alert it was asked for."""

import datetime as dt
import html
import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fieldkit import find, net
from klaxon import alertmanager, board, config, store, words
from klaxon.alertmanager import stamp
from klaxon.web import create_app

from .estate import NOW, example, group, told, z

FIXTURES = Path(__file__).parent / "fixtures" / "phone"


def names(alerts):
    return [a["name"] for a in alerts]


def test_the_board_is_worst_first_and_the_newest_of_each_first(app, am):
    am.fire("Old", "warning", hours=9)
    am.fire("Bad", "critical", hours=20)
    am.fire("New", "warning", hours=1)
    am.fire("Odd", "page")
    got = app.now()
    assert names(got["firing"]) == ["Bad", "New", "Old", "Odd"]
    assert got["quiet"] == [] and got["notices"] == []


def test_alertmanager_down_is_an_error_and_never_an_empty_board(app, am):
    am.down = True
    got = app.web.get("/api/v1/now")
    assert got.status_code == 502 and "did not answer" in got.json()["error"]
    page = app.web.get("/")
    assert page.status_code == 502 and "Nothing needs you" not in page.text


def test_a_missing_watchdog_is_said(app, am):
    am.held.clear()
    assert "Watchdog" in app.now()["notices"][0]
    page = app.web.get("/").text
    assert "Watchdog" in page and "Nothing needs you" not in page


def test_what_nobody_is_told_about_is_apart_and_says_why(app, am):
    am.fire("Hushed", "critical", device="a")
    am.hush("Sam", "known", device="a")
    am.fire("Covered", "warning", inhibited=True)
    am.fire("Unrouted", "critical", receiver="monitoring/null")
    got = app.now()
    assert got["firing"] == []
    assert {a["name"]: a["state_label"] for a in got["quiet"]} == {
        "Hushed": "Silenced",
        "Covered": "Covered by another alert",
        "Unrouted": "Critical, not sent",
    }


def test_a_silence_covers_that_alert_alone_and_can_be_ended(app, am):
    one = am.fire("DeviceOffline", "warning", device="a")
    am.fire("DeviceOffline", "warning", device="b")
    got = app.web.post(f"/api/v1/alerts/{one}/silence", json={"hours": 24})
    assert got.status_code == 200 and got.json()["silence"]["ours"] is True
    assert [a["which"] for a in app.now()["firing"]] == ["b"]
    assert app.web.post(f"/api/v1/alerts/{one}/silence", json={"hours": 4}).status_code == 409
    assert app.web.delete(f"/api/v1/alerts/{one}/silence").json()["silence"] is None
    assert len(app.now()["firing"]) == 2 and not am.silences


def test_a_silence_spares_an_alert_with_the_same_labels_and_more(app, am):
    one = am.fire("Backup", "warning", group="c")
    am.fire("Backup", "warning", group="c", device="db")
    app.web.post(f"/api/v1/alerts/{one}/silence", json={"hours": 4})
    assert [a["which"] for a in app.now()["firing"]] == ["db"]


def test_a_silence_made_elsewhere_is_not_ended_here(app, am):
    one = am.fire("Hushed", "critical", device="a")
    am.hush("Sam", "known", device="a")
    am.hush("Klaxon", "ours", device="a")
    got = app.web.delete(f"/api/v1/alerts/{one}/silence")
    assert got.status_code == 409 and len(am.silences) == 2
    assert app.web.get(f"/api/v1/alerts/{one}").json()["silence"]["ours"] is False


def test_alerts_are_silenced_by_the_labels_they_share(app, am):
    one = am.fire("Off", "critical", device="a")
    am.fire("Off", "warning", device="b")
    am.fire("Down", "critical", device="a")
    ends = (NOW + dt.timedelta(days=3)).isoformat()
    body = {"labels": ["alertname"], "ends_at": ends, "comment": "works"}
    assert app.web.post(f"/api/v1/alerts/{one}/silences", json=body).status_code == 200
    got = app.web.get("/api/v1/silences").json()["items"]
    assert [(i["matchers"], i["covers"], i["comment"]) for i in got] == [
        ("alertname = Off", 2, "works")
    ]
    assert got[0]["ends_at"] == (NOW + dt.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert names(app.now()["firing"]) == ["Down"]
    # it covers more than this alert, so its page does not end it
    assert app.web.get(f"/api/v1/alerts/{one}").json()["silence"]["ours"] is False
    assert app.web.delete(f"/api/v1/alerts/{one}/silence").status_code == 409 and am.silences


def test_a_silence_asked_for_again_is_made_once(app, am, monkeypatch):
    one = am.fire("Off", "critical", device="a")
    other = am.silences[am.hush("Sam", "wider", alertname="Off")]
    other["matchers"][0]["isRegex"] = True
    ends = NOW + dt.timedelta(hours=24)
    whole = am.request

    def lost(method, url, **more):
        got = whole(method, url, **more)
        if method == "POST":
            raise net.GaveUp("POST request gave up (TimeoutError)")
        return got

    def ask(**more):
        body = {"labels": ["alertname"], "ends_at": ends.isoformat(), **more}
        return app.web.post(f"/api/v1/alerts/{one}/silences", json=body).status_code

    monkeypatch.setattr(board.alertmanager.net, "request", lost)
    assert ask() == 502 and len(am.silences) == 2
    monkeypatch.setattr(board.alertmanager.net, "request", whole)
    assert ask() == 200 and len(am.silences) == 2
    assert ask(labels=["alertname", "device"]) == 200 and len(am.silences) == 3
    assert ask(ends_at=(ends + dt.timedelta(hours=1)).isoformat()) == 200 and len(am.silences) == 4


def test_a_silence_made_here_and_widened_elsewhere_is_not_ended_from_the_page(app, am):
    one = am.fire("Off", "critical", device="a")
    app.web.post(f"/api/v1/alerts/{one}/silence", json={"hours": 4})
    made = next(iter(am.silences.values()))["matchers"]
    next(m for m in made if m["name"] == "device").update(value="a", isRegex=True)
    assert app.web.get(f"/api/v1/alerts/{one}").json()["silence"]["ours"] is False


def test_a_rule_is_silenced_from_an_alert_that_has_cleared(app):
    past(app, 9, alertname="Flaps")
    where = "/alerts/9/silences"
    assert re.search(r'value="alertname" checked', app.web.get(where).text)
    ends = (NOW + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    data = {"label": "alertname", "ends": ends}
    review = app.web.post(where, data=data)
    assert review.status_code == 200 and "Silence this rule everywhere" in review.text
    assert not app.web.get("/api/v1/silences").json()["items"]
    data.update(step="confirm", expected=json.dumps({"alertname": "Flaps"}))
    assert app.web.post(where, data=data).status_code == 303
    assert app.web.get("/api/v1/silences").json()["items"][0]["comment"] == "Silenced from Klaxon"


def test_a_page_time_is_in_the_apps_time_zone(app, am):
    one = am.fire("A", "warning")
    summer = dt.datetime(NOW.year + (NOW.month > 5), 7, 1, 12)
    data = {"label": "alertname", "ends": f"{summer:%Y-%m-%dT%H:%M}"}
    path = f"/alerts/{one}/silences"
    assert "12:00 BST" in app.web.post(path, data=data).text
    assert not am.silences
    data.update(step="confirm", expected=json.dumps({"alertname": "A"}))
    assert app.web.post(path, data=data).status_code == 303
    assert next(iter(am.silences.values()))["endsAt"] == f"{summer:%Y-%m-%d}T11:00:00Z"


@pytest.mark.parametrize(
    "asked",
    [
        {"labels": []},
        {"labels": ["nope"]},
        {"ends_at": (NOW - dt.timedelta(minutes=1)).isoformat()},
        {"ends_at": (NOW + dt.timedelta(days=400)).isoformat()},
        {"ends_at": "2026-01-01T00:00:00"},
    ],
)
def test_a_silence_that_covers_nothing_or_never_ends_is_refused(app, am, asked):
    one = am.fire("A", "warning")
    ends = (NOW + dt.timedelta(hours=1)).isoformat()
    body = {"labels": ["alertname"], "ends_at": ends, **asked}
    assert app.web.post(f"/api/v1/alerts/{one}/silences", json=body).status_code == 422
    page = app.web.post(f"/alerts/{one}/silences", data={"why": "kept <b>", "ends": "soon"})
    assert page.status_code == 422 and "kept &lt;b&gt;" in page.text and not am.silences


def test_every_silence_is_listed_and_any_can_be_ended(app, am):
    for device in ("a", "b"):
        am.fire("Off", "critical", device=device)
    wide = am.hush("Sam", "works", hours=9, alertname="Off")
    am.silences[wide]["matchers"].append(
        {"name": "device", "value": "x.*", "isRegex": True, "isEqual": False}
    )
    am.hush("Alex", "known <b>", hours=5, device="a")
    am.silences[am.hush("Sam", "over", device="b")]["status"]["state"] = "expired"
    later = am.hush("Sam", "later", hours=30, device="b")
    am.silences[later]["status"]["state"] = "pending"
    got = app.web.get("/api/v1/silences").json()["items"]
    assert [(i["by"], i["started"]) for i in got] == [("Alex", True), ("Sam", True), ("Sam", False)]
    assert got[1]["matchers"] == "alertname = Off, device !~ x.*"
    page = app.web.get("/silences").text
    assert "known &lt;b&gt;" in page and "Not started" in page
    left = app.web.delete(f"/api/v1/silences/{wide}")
    assert [i["comment"] for i in left.json()["items"]] == ["known <b>", "later"]
    assert app.web.delete(f"/api/v1/silences/{wide}").status_code == 409
    assert app.web.post(f"/silences/{wide}/end").status_code == 409
    assert app.web.post(f"/silences/{later}/end").status_code == 303 and later not in am.silences


def test_silences_that_could_not_be_read_are_never_shown_as_none(app, am, monkeypatch):
    whole = am.request

    def no_silences(method, url, **more):
        am.down = url.endswith("/silences")
        return whole(method, url, **more)

    monkeypatch.setattr(board.alertmanager.net, "request", no_silences)
    for path in ("/silences", "/api/v1/silences"):
        got = app.web.get(path)
        assert (
            got.status_code == 502 and "is not known" in got.text and "Nothing is" not in got.text
        )


@pytest.mark.parametrize("hours", [0, 5, 100000])
def test_only_the_offered_lengths_are_taken(app, am, hours):
    one = am.fire("A", "warning")
    got = app.web.post(f"/api/v1/alerts/{one}/silence", json={"hours": hours})
    assert got.status_code == 422 and not am.silences


def test_a_refusal_shows_on_the_alerts_own_page(app, am):
    one = am.fire("A", "warning", device="a")
    am.hush("Sam", "known", device="a")
    page = app.web.post(f"/alerts/{one}/silence", data={"hours": 4})
    assert page.status_code == 409 and "already silenced" in page.text


def test_an_alert_can_be_copied_and_shared_whole(app, am):
    one = am.fire("Full", "critical", hours=2, notes={"summary": "Nearly <full>."}, device="a")
    text = app.web.get(f"/api/v1/alerts/{one}").json()["report"]
    since = (NOW - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert text == (
        "Alert: Full (a)\n\nNearly <full>.\n\n"
        f"State: Critical\nSeverity: Critical\nStarted: {since}\n"
        "Query: https://prometheus.example/graph?g0.expr=up\n\n"
        "Labels:\n- alertname: Full\n- device: a\n- severity: critical"
    )
    page = app.web.get(f"/alerts/{one}").text
    for button in ("copy", "share"):
        assert html.unescape(re.search(f'data-{button}="([^"]*)"', page)[1]) == text


def test_a_silenced_alerts_text_says_by_whom_until_when_and_why(app, am):
    one = am.fire("Hushed", "critical", device="a")
    am.hush("Sam", "known", hours=5, device="a")
    until = (NOW + dt.timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    said = f"Silenced until: {until}\nSilenced by: Sam\nSilence reason: known\n"
    assert said in app.web.get(f"/api/v1/alerts/{one}").json()["report"]


def test_another_sites_page_cannot_silence_or_forge(app, am):
    one = am.fire("A", "warning")
    evil = {"Origin": "https://evil.example"}
    for path, body in (
        (f"/api/v1/alerts/{one}/silence", {"hours": 4}),
        (f"/api/v1/alerts/{one}/silences", {"labels": ["alertname"], "ends_at": z(NOW)}),
        ("/silences/1/end", None),
        ("/hooks/alertmanager", group(told("firing", one, alertname="A"))),
    ):
        assert app.web.post(path, json=body, headers=evil).status_code == 403
    assert not am.silences and not app.sent


def reads(app, am, first, last):
    for minute in range(first, last + 1):
        read(app, am, minute)


def read(app, am, minutes):
    store.record(
        app.db,
        am.alerts(),
        (NOW + dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def test_an_alert_that_clears_moves_to_the_history(app, am, monkeypatch):
    # Opening the alert records a read too. Keep it on the same clock as the simulated polls.
    minute = 0
    monkeypatch.setattr(alertmanager, "now", lambda: stamp(NOW + dt.timedelta(minutes=minute)))
    one = am.fire("Gone", "warning", hours=2)
    read(app, am, 0)
    am.clear(one)
    now = app.web.get(f"/api/v1/alerts/{one}").json()
    assert (now["state_label"], now["ended_at"]) == ("Not reported just now", None)
    reads(app, am, 1, 2)
    assert store.ended(app.db, "", 1)[1] == 0  # an Alertmanager that restarted looks the same
    reads(app, am, 3, 4)
    minute = 4
    got = app.web.get("/api/v1/history").json()["items"][0]
    assert (got["name"], got["state_label"], got["lasted"]) == ("Gone", "Cleared", "2 h")
    # its notification may be tapped long after
    assert app.web.get(f"/api/v1/alerts/{one}").json()["state_label"] == "Cleared"


def test_an_alert_that_comes_back_with_the_same_start_never_cleared(app, am):
    am.fire("Back", "warning", hours=2)
    read(app, am, 0)
    held, am.held = am.held, []
    reads(app, am, 1, 6)
    assert store.ended(app.db, "back", 1)[1] == 1
    am.held = held
    read(app, am, 7)
    assert store.ended(app.db, "", 1)[1] == 0


@pytest.mark.parametrize("back", [2, 60])
def test_time_nobody_was_reading_ends_nothing(app, am, back):
    one = am.fire("Still", "critical", hours=2)
    read(app, am, 0)
    am.clear(one)
    read(app, am, back)  # the first read after the outage, of an Alertmanager just restarted
    reads(app, am, back + 1, back + 2)
    assert store.ended(app.db, "", 1)[1] == 0
    reads(app, am, back + 3, back + 4)
    assert store.ended(app.db, "", 1)[1] == 1


def test_two_reads_at_once_after_an_outage_end_nothing(app, am, monkeypatch):
    one = am.fire("Still", "critical", hours=2)
    read(app, am, 0)
    am.clear(one)  # an Alertmanager just restarted
    whole, other = app.db.tx, threading.Thread(target=read, args=(app, am, 60))

    @contextmanager
    def tx():
        with whole() as c:
            yield c
        if other.ident is None:  # the page's read lands in the loop's first gap, if it leaves one
            other.start()
            other.join(1)

    monkeypatch.setattr(app.db, "tx", tx)
    read(app, am, 60)
    other.join()
    assert store.ended(app.db, "", 1)[1] == 0


def test_a_start_that_moves_earlier_is_the_same_firing(app, am):
    am.fire("Two servers", "warning", hours=1)
    read(app, am, 0)
    am.held[-1]["startsAt"] = z(NOW - dt.timedelta(hours=1, minutes=5))
    reads(app, am, 1, 6)
    assert app.db.one("SELECT COUNT(*) AS n FROM firings WHERE name = 'Two servers'")["n"] == 1


def test_alertmanagers_word_that_it_cleared_is_taken_at_once(app, am):
    one = am.fire("Gone", "warning", hours=2)
    app.now()
    am.clear(one)
    hook(app, told("resolved", one, alertname="Gone"))
    assert app.web.get(f"/api/v1/alerts/{one}").json()["state_label"] == "Cleared"


def at(minutes):
    return stamp(NOW + dt.timedelta(minutes=minutes))


def span(app, number):
    """Each firing of one alert as (start, end), the first first."""
    rows = app.db.all(
        "SELECT started, ended FROM firings WHERE fingerprint = ? ORDER BY started", number
    )
    return [(r["started"], r["ended"]) for r in rows]


def resolved(number, start, end):
    times = {"startsAt": at(start), "endsAt": at(end)}
    return {**told("resolved", number, alertname="Twice"), **times}


def refire(am, start):
    """The same rule firing afresh: Alertmanager holds one alert for a fingerprint."""
    number = am.fire("Twice", "warning")
    am.held = [a for a in am.held if a["fingerprint"] != number] + [am.held[-1]]
    am.held[-1]["startsAt"] = at(start)
    return number


def test_a_resolution_sent_again_leaves_an_earlier_firing_alone(app, am):
    one = refire(am, -5)
    read(app, am, 0)
    refire(am, 1)
    read(app, am, 1)
    am.clear(one)
    app.answer = "failed: push"
    assert hook(app, resolved(one, 1, 2)).status_code == 503
    app.answer = "sent"
    for _ in range(2):
        assert hook(app, resolved(one, 1, 2)).is_success
        assert span(app, one) == [(at(-5), None), (at(1), at(2))]
    reads(app, am, 2, 5)
    assert span(app, one) == [(at(-5), at(0)), (at(1), at(2))]


def test_a_resolution_sent_again_does_not_end_a_firing_that_is_back(app, am):
    one = refire(am, -5)
    read(app, am, 0)
    hook(app, resolved(one, -5, 1))
    read(app, am, 2)  # asked for after the resolution, so it is firing after all
    hook(app, resolved(one, -5, 1))
    assert span(app, one) == [(at(-5), None)]
    hook(app, resolved(one, -5, 3))  # another resolution, not the first again
    assert span(app, one) == [(at(-5), at(3))]


@pytest.mark.parametrize("start", [-6, -4])
def test_a_resolution_with_another_start_ends_the_firing_it_overlaps_once(app, am, start):
    one = refire(am, -5)
    read(app, am, 0)
    hook(app, resolved(one, start, 1))
    assert span(app, one) == [(at(-5), at(1))]
    refire(am, 1)
    read(app, am, 2)
    hook(app, resolved(one, start, 1))
    assert span(app, one) == [(at(-5), at(1)), (at(1), None)]


def test_a_resolution_of_a_firing_never_read_does_not_end_the_one_before(app, am):
    one = refire(am, -5)
    read(app, am, 0)
    hook(app, resolved(one, 1, 2))
    assert span(app, one) == [(at(-5), None)]


@pytest.fixture
def slow(app, am, monkeypatch):
    """Start a real read of the board and hold its answer back. Call what is given to let go."""
    whole, held = am.request, []

    def request(*args, **more):
        got = whole(*args, **more)  # the answer is as of now, however late it lands
        if threading.current_thread() in waits:
            answered, go = waits[threading.current_thread()]
            answered.set()
            assert go.wait(10)
        return got

    waits = {}
    monkeypatch.setattr(alertmanager.net, "request", request)

    def begin():
        thread = threading.Thread(target=board.now, args=(app.db, app.s))
        waits[thread] = answered, go = threading.Event(), threading.Event()
        held.append((thread, go))
        thread.start()
        assert answered.wait(10)

        def finish():
            go.set()
            thread.join(10)
            assert not thread.is_alive()

        return finish

    yield begin
    for thread, go in held:
        go.set()
        thread.join(10)


def test_a_read_from_before_the_resolution_does_not_undo_it(app, am, slow):
    one = refire(am, -5)
    app.now()
    finish = slow()
    am.clear(one)
    hook(app, resolved(one, -5, 0))
    finish()
    assert span(app, one) == [(at(-5), at(0))]
    got = app.web.get("/api/v1/history").json()["items"]
    assert [(a["id"], a["ended_at"]) for a in got] == [(one, at(0))]


def test_a_firing_only_the_overtaken_read_caught_is_kept_with_its_end(app, am, slow):
    one = refire(am, -5)
    finish = slow()
    am.clear(one)
    hook(app, resolved(one, -5, 0))
    finish()
    assert span(app, one) == [(at(-5), at(0))]


def test_a_firing_only_the_overtaken_read_caught_is_kept_when_the_next_one_ended_too(app, am, slow):
    one = refire(am, -5)
    finish = slow()
    hook(app, resolved(one, -5, -3))
    hook(app, resolved(one, -2, 0))  # no read caught this one
    finish()
    assert span(app, one) == [(at(-5), at(-3))]


@pytest.mark.parametrize("over", [False, True])
def test_a_firing_only_the_overtaken_read_caught_is_kept_beside_a_later_one(app, am, slow, over):
    one = refire(am, -5)
    finish = slow()
    hook(app, resolved(one, -5, -3))
    refire(am, -2)
    app.now()  # a newer read has kept the next firing already
    if over:
        am.clear(one)
        hook(app, resolved(one, -2, 0))
    finish()
    assert span(app, one) == [(at(-5), at(-3)), (at(-2), at(0) if over else None)]


def test_a_resolution_does_not_hide_the_firing_after_it(app, am, slow):
    one = refire(am, -5)
    app.now()
    refire(am, -1)
    finish = slow()
    hook(app, resolved(one, -5, -2))
    finish()
    assert span(app, one) == [(at(-5), at(-2)), (at(-1), None)]


def test_a_read_that_a_later_one_overtook_changes_nothing_the_later_one_saw(app, am, slow):
    one = refire(am, -5)
    am.held[-1]["annotations"] = {"summary": "old words"}
    finish = slow()
    refire(am, -2)  # it cleared and fired again
    am.held[-1]["annotations"] = {"summary": "new words"}
    app.now()
    seen = store.last_read(app.db)
    finish()
    assert span(app, one) == [(at(-2), None)]
    assert store.latest(app.db, one)["annotations"] == {"summary": "new words"}
    assert store.last_read(app.db) == seen


def test_an_overtaken_read_does_not_reopen_what_went_missing_but_a_new_one_does(app, am):
    one = refire(am, -5)
    read(app, am, 0)
    held, late = am.held, store.ask(app.db)
    am.held = []
    reads(app, am, 1, 5)
    assert span(app, one) == [(at(-5), at(0))]
    store.record(app.db, held, at(5), late)
    assert span(app, one) == [(at(-5), at(0))]
    am.held = held
    read(app, am, 6)
    assert span(app, one) == [(at(-5), None)]


def test_an_overtaken_read_still_adds_what_no_other_read_caught(app, am, slow):
    one = refire(am, -5)
    finish = slow()
    am.clear(one)
    app.now()
    finish()
    assert span(app, one) == [(at(-5), None)]


def test_ending_what_went_missing_looks_only_at_what_is_open(app, am):
    with app.db.tx() as c:
        c.executemany(
            "INSERT INTO firings VALUES (?, ?, ?, ?, 'Old', '', '{}', '{}', 'old', '')",
            [(f"old{n}", at(-n - 60), at(-n - 50), at(-n - 50)) for n in range(2000)],
        )
    gone, still = refire(am, -5), am.fire("Still", "warning")
    read(app, am, 0)
    am.clear(gone)
    said = []
    whole = app.db.tx

    @contextmanager
    def tx():
        with whole() as c:
            c.set_trace_callback(said.append)
            yield c
            c.set_trace_callback(None)

    app.db.tx = tx
    reads(app, am, 1, 4)
    app.db.tx = whole
    assert span(app, gone) == [(at(-5), at(0))] and span(app, still)[0][1] is None
    assert store.ended(app.db, "", 1)[1] == 2001
    ending = [sql for sql in said if sql.startswith("UPDATE firings SET ended = seen")]
    plan = [r["detail"] for r in app.db.all("EXPLAIN QUERY PLAN " + ending[-1])]
    assert plan == ["SEARCH firings USING INDEX firings_open (seen<?)"]


@pytest.mark.parametrize("broken", ["ask", "record"])
def test_a_history_that_cannot_be_written_hides_nothing(app, am, monkeypatch, broken):
    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")

    am.fire("Down", "critical")
    monkeypatch.setattr(store, broken, full)
    monkeypatch.setattr(store, "clear", full)
    assert names(app.now()["firing"]) == ["Down"]
    assert hook(app, told("resolved", "a1", alertname="Gone")).is_success


def test_the_history_is_searched_by_what_it_says(app, am):
    one = am.fire("Gone", "warning", hours=2, notes={"summary": "The café is dark"})
    app.now()
    store.clear(app.db, one, stamp(NOW - dt.timedelta(hours=2)), stamp(NOW))
    found = {q: store.ended(app.db, q, 1)[1] for q in ("cafe dark", "gone", "summary")}
    assert found == {"cafe dark": 1, "gone": 1, "summary": 0}


def past(app, number, hours=1, **words):
    """One alert that fired ``number`` hours ago and has cleared."""
    began = NOW - dt.timedelta(hours=number)
    over = (began + dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    labels = {"alertname": "Down", **words}
    one = {"fingerprint": f"{number:x}", "startsAt": z(began), "labels": labels, "annotations": {}}
    store.record(app.db, [one], over)
    store.clear(app.db, one["fingerprint"], stamp(began), over)


def test_the_search_index_keeps_up_and_asks_only_for_what_matches(app, am):
    for number, name in ((90, "Größe one"), (80, 'say "two"'), (70, "x9 three")):
        past(app, number, name=name)
    want = {
        "GROSSE": 0,
        "größe one": 1,
        '"two"': 1,
        "x9": 1,
        "x9 hree": 1,
        "three two": 0,
        "\0ab": 0,
    }
    assert {q: store.ended(app.db, q, 1)[1] for q in want} == want
    am.fire("Moved", "warning", hours=1, name="before")
    read(app, am, 0)
    am.held[-1]["startsAt"] = z(NOW - dt.timedelta(hours=2))  # its row is replaced
    am.held[-1]["annotations"] = {"summary": "after"}
    read(app, am, 1)
    app.db.run("DELETE FROM firings WHERE fingerprint = '5a'")
    app.db.run("INSERT INTO firings_words (firings_words, rank) VALUES ('integrity-check', 1)")
    assert store.ended(app.db, "größe", 1)[1] == 0
    plan = app.db.all(
        "EXPLAIN QUERY PLAN SELECT * FROM firings WHERE ended IS NOT NULL AND rowid IN"
        " (SELECT rowid FROM firings_words WHERE firings_words MATCH 'two')"
    )
    assert not any(r["detail"].startswith("SCAN firings ") for r in plan)


def test_history_keeps_the_end_of_long_entries_across_startup(app):
    text = "a" * (find.MAX_FOLD - len("down ") - 2) + "bridge Café zx"
    past(app, 9, name=text)
    assert store.ended(app.db, "bridge cafe zx", 1)[1] == 1
    whole = "down " + text.lower().replace("é", "e")
    for before in (whole, whole[: find.MAX_FOLD]):
        app.db.run("UPDATE firings SET search = ?", before)
        again = store.DB(app.db.path, store.SCHEMA, store.migrate)
        assert again.one("SELECT search FROM firings")["search"] == whole
        assert store.ended(again, "bridge café zx", 1)[1] == 1
        assert store.ended(again, "zx", 1)[1] == 1
        assert store.ended(again, "bridge xy", 1)[1] == 0


@pytest.mark.parametrize("start", ["ﬃ", "e\u0301"])
def test_history_recognizes_a_prefix_of_the_folded_index(app, start):
    text = start + "a" * find.MAX_FOLD + " tail"
    past(app, 9, name=text)
    whole = "down " + find.fold(start) + "a" * find.MAX_FOLD + " tail"
    app.db.run("UPDATE firings SET search = ?", whole[: find.MAX_FOLD])
    again = store.DB(app.db.path, store.SCHEMA, store.migrate)
    assert again.one("SELECT search FROM firings")["search"] == whole
    assert store.ended(again, "tail", 1)[1] == 1


def test_history_folds_a_word_across_the_boundary(app):
    text = "a" * (find.MAX_FOLD - len("down ") - 2) + "ΟΣΑ"
    past(app, 9, name=text)
    assert store.ended(app.db, "ΟΣΑ", 1)[1] == 1


def test_a_database_from_before_the_index_is_searched_whole(app):
    past(app, 9, name="Café")
    with app.db.tx() as c:
        for kind, name in c.execute(
            "SELECT type, name FROM sqlite_master WHERE type = 'trigger' OR name = 'firings_words'"
        ).fetchall():
            c.execute(f"DROP {kind} {name}")
        c.execute("UPDATE firings SET search = 'Down Café'")
    again = store.DB(app.db.path, store.SCHEMA, store.migrate)
    assert store.ended(again, "cafe", 1)[1] == 1
    asked = []
    with again.tx() as c:  # one that is in step is left alone: a full disk must not stop a start
        c.set_trace_callback(asked.append)
        store.migrate(c)
    assert not any("rebuild" in sql for sql in asked)


def test_the_noisiest_rules_come_first_with_how_long_they_fired(app, am):
    for number in (30, 20, 10):
        past(app, number, hours=2)
    past(app, 40, hours=9, alertname="Slow & steady")
    am.held.clear()  # the Watchdog never reaches the history
    am.fire("Slow & steady", "warning", hours=5)
    read(app, am, 0)
    got = app.web.get("/api/v1/noisiest").json()["items"]
    assert [(r["name"], r["fired"], r["lasted"]) for r in got] == [
        ("Down", 3, "6 h"),
        ("Slow & steady", 2, "14 h"),
    ]
    page = app.web.get("/noisiest").text
    assert "Fired 3 times" in page and "/history?q=Slow+%26+steady" in page


def test_a_failed_read_ends_nothing(app, am):
    am.fire("Still", "warning")
    app.now()
    am.down = True
    with pytest.raises(board.Unread):
        board.now(app.db, app.s)
    assert store.ended(app.db, "", 1)[1] == 0


def test_an_unknown_alert_is_a_404_and_a_wrong_address_never_reaches_alertmanager(app):
    assert app.web.get("/api/v1/alerts/abc123").status_code == 404
    assert app.web.get("/api/v1/alerts/../receivers").status_code in (404, 422)
    assert app.web.get("/api/v1/alerts/NOPE").status_code == 422


def hook(app, *alerts, **more):
    return app.web.post("/hooks/alertmanager", json=group(*alerts, **more))


def test_one_alert_opens_itself_and_a_group_opens_the_board(app):
    notes = {"summary": "It is down.", "description": "It is down and stays down."}
    hook(app, told("firing", "a1", notes, alertname="Down", severity="critical", name="web"))
    many = [
        told("firing", f"b{n}", alertname="Off", severity="warning", device=f"d{n}")
        for n in range(7)
    ]
    hook(app, *many)
    one, group_ = app.sent
    assert (one.title, one.body) == ("Critical: Down", "web · It is down and stays down.")
    assert (one.open, one.priority) == ("alerts/a1", 1)
    assert one.link == "https://klaxon.example/alerts/a1"
    assert (group_.title, group_.open, group_.priority) == ("Warning: Off (7)", "now", 0)
    assert group_.body == "d0 · d1 · d2 · d3 · d4 · 2 more"


def test_a_group_that_clears_is_quiet_and_replaces_what_it_said(app):
    key = "x" * 80
    hook(app, told("firing", "a1", alertname="Down", severity="critical"), key=key + "1")
    hook(app, told("resolved", "a1", alertname="Down", severity="critical"), key=key + "1")
    hook(app, told("firing", "a2", alertname="Other", severity="critical"), key=key + "2")
    fired, cleared, other = app.sent
    assert (cleared.title, cleared.priority) == ("Cleared: Down", -1)
    assert fired.collapse == cleared.collapse != other.collapse and len(other.collapse) <= 64


def test_a_group_partly_cleared_is_told_by_what_still_fires(app):
    hook(
        app,
        told("resolved", "a1", alertname="Off", severity="critical", device="a"),
        told("firing", "a2", alertname="Off", severity="warning", device="b"),
    )
    assert (app.sent[0].title, app.sent[0].open) == ("Warning: Off", "alerts/a2")


def test_a_mixed_group_is_told_by_its_worst(app):
    hook(
        app,
        told("firing", "a1", alertname="DiskSlow", severity="warning"),
        told("firing", "a2", alertname="HostDown", severity="critical"),
    )
    assert (app.sent[0].title, app.sent[0].priority) == ("Critical: HostDown (2)", 1)


def test_a_title_annotation_replaces_the_alert_name(app):
    hook(app, told("firing", "a1", alertname="X", severity="info"), title="The wash has finished")
    hook(app, told("resolved", "a1", alertname="X", severity="info"), title="The wash has finished")
    assert [s.title for s in app.sent] == [
        "The wash has finished",
        "Cleared: The wash has finished",
    ]


@pytest.mark.parametrize("answer", ["off", "failed: push"])
def test_a_notification_that_reached_nobody_is_tried_again(app, answer):
    app.answer = answer
    assert hook(app, told("firing", "a1", alertname="A")).status_code == 503


def test_which_one_is_never_the_exporters_own_address():
    assert words.which({"instance": "10.1.2.3:8080", "pod": "shop-0"}) == "shop-0"
    assert words.which({"instance": "10.1.2.3", "pod": "exporter-0"}) == "10.1.2.3"
    assert words.which({"instance": "x", "friendly_name": "Hall"}) == "Hall"
    assert words.which({"instance": "10.1.2.3:8080", "pod": "exporter-0", "node": "n1"}) == "n1"


def test_a_rule_can_link_to_what_the_alert_is_about(app, am):
    where = {"link_url": "https://home.example/x"}
    one = am.fire("A", "warning", notes={**where, "link_name": "Home <Hub>"})
    got = app.web.get(f"/api/v1/alerts/{one}").json()
    assert got["link"] == {"name": "Home <Hub>", "url": "https://home.example/x"}
    assert "Link: https://home.example/x" in got["report"]
    assert ">Open Home &lt;Hub&gt;</a>" in app.web.get(f"/alerts/{one}").text
    unnamed = am.fire("B", "warning", notes=where)
    assert app.web.get(f"/api/v1/alerts/{unnamed}").json()["link"]["name"] == "link"


def test_only_web_links_are_shown(app, am):
    bad = {"runbook_url": "javascript:alert(1)", "link_url": "javascript:alert(2)"}
    one = am.fire("A", "warning", notes={**bad, "summary": "<b>x"})
    page = app.web.get(f"/alerts/{one}").text
    assert "javascript:" not in page and "&lt;b&gt;x" in page


def test_a_link_a_rule_got_wrong_does_not_hide_the_alert(app, am):
    bad = {"runbook_url": "https:///x", "link_url": "https://home.example/Attic sensor"}
    one = am.fire("A", "warning", notes=bad)
    got = app.web.get(f"/api/v1/alerts/{one}").json()
    assert got["link"] is None and got["runbook_url"] is None
    assert app.web.get(f"/alerts/{one}").status_code == 200


def test_metrics_carry_the_last_good_read(app):
    app.now()
    text = app.web.get("/metrics").text
    line = next(x for x in text.splitlines() if x.startswith("klaxon_last_success_timestamp"))
    assert abs(float(line.split()[1]) - dt.datetime.now().timestamp()) < 60
    assert app.web.put(f"/api/v1/devices/{'a' * 64}", json={"environment": "sandbox"}).is_success
    assert "fieldkit_phones_registered 1" in app.web.get("/metrics").text


def test_with_no_host_configured_only_local_names_are_answered(app, monkeypatch, caplog):
    monkeypatch.delenv("KLAXON_PUBLIC_URL")
    monkeypatch.delenv("KLAXON_ALLOWED_HOSTS")
    web = TestClient(create_app(config.load(), app.db))
    assert "set KLAXON_ALLOWED_HOSTS): localhost only" in caplog.text

    def status(path, host):
        return web.get(path, headers={"Host": host}).status_code

    for host in ("localhost:8080", "127.0.0.1:8080", "[::1]:8080"):
        assert status("/api/v1/now", host) == 200
    for host in ("klaxon:8080", "192.0.2.1:8080"):
        assert status("/api/v1/now", host) == 400
        assert status("/health", host) == status("/metrics", host) == 200


def test_a_configured_host_is_answered_without_a_warning(app, monkeypatch, caplog):
    monkeypatch.delenv("KLAXON_PUBLIC_URL")
    monkeypatch.setenv("KLAXON_ALLOWED_HOSTS", "klaxon")
    web = TestClient(create_app(config.load(), app.db))
    assert "No allowed hosts" not in caplog.text
    assert web.get("/api/v1/now", headers={"Host": "klaxon:8080"}).status_code == 200


def frozen(got):
    """The answer with every time moved, by the same amount, to one fixed day."""
    day = dt.datetime(2026, 1, 2, 9, 0, tzinfo=dt.timezone.utc)

    def moved(m):
        at = day + (dt.datetime.fromisoformat(m[0]) - NOW)
        return at.strftime("%Y-%m-%dT%H:%M:00Z")

    return json.loads(re.sub(r"\d{4}-\d\d-\d\dT[\d:]{8}Z", moved, json.dumps(got)))


def test_the_phones_fixtures_are_real_answers(app, am, request, monkeypatch):
    monkeypatch.setattr(board.alertmanager, "now", lambda: board.alertmanager.stamp(NOW))
    ids = example(am)
    for hours, name, which in ((6, "HostDown", "press-01"), (30, "DiskSlow", "vault-01")):
        over = (NOW - dt.timedelta(hours=hours - 1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        store.record(
            app.db,
            [
                {
                    "fingerprint": f"{hours:016x}",
                    "startsAt": z(NOW - dt.timedelta(hours=hours)),
                    "labels": {"alertname": name, "severity": "warning", "name": which},
                    "annotations": {"summary": f"{which} needed a look."},
                }
            ],
            over,
        )
        store.clear(app.db, f"{hours:016x}", stamp(NOW - dt.timedelta(hours=hours)), over)
    app.now()
    for file, path in (
        ("now", "now"),
        ("history", "history"),
        ("noisiest", "noisiest"),
        ("silences", "silences"),
        ("alert", f"alerts/{ids['backup']}"),
        ("silenced", f"alerts/{ids['ours']}"),
        ("elsewhere", f"alerts/{ids['silenced']}"),
        ("cleared", f"alerts/{6:016x}"),
    ):
        got = frozen(app.web.get(f"/api/v1/{path}").json())
        kept = FIXTURES / f"{file}.json"
        if request.config.getoption("--write-fixtures"):
            kept.write_text(json.dumps(got, indent=2) + "\n")
        assert got == json.loads(kept.read_text()), f"{file}.json: rerun with --write-fixtures"


def test_history_opens_each_cleared_occurrence_even_when_refiring_or_offline(app, am):
    for hours in (18, 10):
        one = am.fire("Repeated", "warning", hours=hours, notes={"summary": f"Event {hours}"})
        app.now()
        am.clear(one)
        began = NOW - dt.timedelta(hours=hours)
        store.clear(app.db, one, stamp(began), stamp(began + dt.timedelta(hours=1)))
    one = am.fire("Repeated", "warning", notes={"summary": "Live alert"})
    assert "Live alert" in app.web.get(f"/alerts/{one}").text
    am.down = True
    listing = app.web.get("/history")
    links = re.findall(r'href="(/history/[^"]+)"', listing.text)
    assert len(set(links)) == 2
    for link, hours in zip(links, (10, 18)):
        page = app.web.get(link)
        assert page.status_code == 200 and f"Event {hours}" in page.text
        assert 'href="/history"' in page.text and "Live alert" not in page.text
        assert f'href="/alerts/{one}">Open latest alert' in page.text
        assert f'href="/alerts/{one}/silences">Silence by label' in page.text
        assert f'action="/alerts/{one}/silence' not in page.text
    am.down = False
    assert "Live alert" in app.web.get(f"/alerts/{one}").text
    assert "alertname" in app.web.get(f"/alerts/{one}/silences").text
    assert "Event 18" in app.web.get(links[1]).text and not am.silences
    app.db.run("DELETE FROM firings WHERE ended IS NOT NULL")
    gone = app.web.get(links[0], headers={"accept": "text/html"})
    assert gone.status_code == 404 and "no longer in History" in gone.text


def test_review_shows_every_selected_value_and_back_keeps_the_reason(app, am):
    one = am.fire("Off", "critical", device="a")
    path = f"/alerts/{one}/silences"
    data = {
        "label": ["alertname", "device"],
        "why": "work <later>",
        "ends": (NOW + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
    }
    review = app.web.post(path, data=data)
    assert (
        "Silence matching alerts" in review.text
        and "Silence this rule everywhere" not in review.text
    )
    assert "<dt>device</dt><dd>a</dd>" in review.text and "future alerts" in review.text
    edit = app.web.post(path, data={**data, "step": "edit"})
    assert 'value="work &lt;later&gt;"' in edit.text and 'value="device" checked' in edit.text
    assert not am.silences
    data.update(step="confirm", expected=json.dumps({"alertname": "Off", "device": "other"}))
    assert app.web.post(path, data=data).status_code == 409 and not am.silences
    data["expected"] = json.dumps({"alertname": "Off", "device": "a"})
    assert app.web.post(path, data=data).status_code == 303 and len(am.silences) == 1


def test_phone_label_silence_must_match_the_reviewed_values(app, am):
    one = am.fire("Off", "critical", device="a")
    path = f"/api/v1/alerts/{one}/silences"
    body = {
        "labels": ["alertname", "device"],
        "ends_at": z(NOW + dt.timedelta(hours=4)),
        "expected": {"alertname": "Off", "device": "b"},
    }
    refused = app.web.post(path, json=body)
    assert refused.status_code == 409 and "labels changed" in refused.text and not am.silences
    body["expected"] = {"alertname": "Off", "device": "a"}
    assert app.web.post(path, json=body).status_code == 200
    assert len(am.silences) == 1
    matchers = next(iter(am.silences.values()))["matchers"]
    assert {m["name"]: m["value"] for m in matchers} == body["expected"]
