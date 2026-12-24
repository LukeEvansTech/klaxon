"""Alertmanager's own API (v2): what is firing, what is silenced, and making or ending a silence."""

from __future__ import annotations

import datetime as dt
from typing import Any

from fieldkit import net

BY = "Klaxon"  # who a silence made here is by
HOURS = {4: "4 hours", 24: "1 day", 168: "1 week"}  # how long a silence made here may last
RETRY = net.Retry(attempts=2, deadline=8)  # a person is waiting for the page
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def stamp(when: str | dt.datetime) -> str:
    """Any time Alertmanager gives, to the second in UTC, so two stamps compare as text."""
    if isinstance(when, str):
        when = dt.datetime.fromisoformat(when)
    return when.astimezone(dt.timezone.utc).strftime(STAMP)


def now() -> str:
    return stamp(dt.datetime.now(dt.timezone.utc))


def _get(base: str, path: str) -> Any:
    return net.request("GET", f"{base}/api/v2/{path}", retry=RETRY).json()


def alerts(base: str) -> list[dict[str, Any]]:
    """Every alert it holds, each with its silences whole under ``silences``."""
    found = _get(base, "alerts")
    held = {s["id"]: s for s in _get(base, "silences")} if _silenced(found) else {}
    for a in found:
        a["silences"] = [held[i] for i in a["status"]["silencedBy"] if i in held]
    return found


def silences(base: str) -> list[dict[str, Any]]:
    """Every silence that is on or still to start, whoever made it."""
    return [s for s in _get(base, "silences") if s["status"]["state"] != "expired"]


def _silenced(found: list[dict[str, Any]]) -> bool:
    return any(a["status"]["silencedBy"] for a in found)


def silence(base: str, a: dict[str, Any], held: list[dict[str, Any]], hours: int) -> None:
    """Silence the alert ``a`` alone. A silence on its labels also covers any alert that has all
    of them and more, so the labels only such a one has are matched as empty."""
    labels = a["labels"]
    also = {
        name
        for other in held
        if labels.items() <= other["labels"].items()
        for name in other["labels"].keys() - labels.keys()
    }
    ends = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)
    comment = f"Silenced for {HOURS[hours]} from Klaxon"
    silence_labels(base, {**labels, **dict.fromkeys(also, "")}, ends, comment)


def silence_labels(base: str, labels: dict[str, str], ends: dt.datetime, comment: str) -> None:
    """Silence every alert that has all of ``labels``, now or later."""
    net.request(
        "POST",
        f"{base}/api/v2/silences",
        json_body={
            "matchers": [
                {"name": k, "value": v, "isRegex": False, "isEqual": True}
                for k, v in sorted(labels.items())
            ],
            "startsAt": now(),
            "endsAt": stamp(ends),
            "createdBy": BY,
            "comment": comment,
        },
        retry=RETRY,
    )


def silenced(base: str, labels: dict[str, str], ends: dt.datetime) -> bool:
    """Whether a silence on exactly ``labels`` until ``ends`` is on already."""
    asked = {(name, value, False, True) for name, value in labels.items()}
    return any(
        s["status"]["state"] == "active"
        and stamp(s["endsAt"]) == stamp(ends)
        and asked
        == {(m["name"], m["value"], m["isRegex"], m.get("isEqual", True)) for m in s["matchers"]}
        for s in silences(base)
    )


def end_silence(base: str, silence_id: str) -> None:
    net.request("DELETE", f"{base}/api/v2/silence/{silence_id}", retry=RETRY)
