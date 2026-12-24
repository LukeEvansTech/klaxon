"""An invented Alertmanager that answers from memory, for the tests and scripts/demo.py."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from types import SimpleNamespace
from typing import Any

from fieldkit import net

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def z(when: dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S.123Z")


class Alertmanager:
    def __init__(self) -> None:
        self.held: list[dict[str, Any]] = []
        self.silences: dict[str, dict[str, Any]] = {}
        self.down = False
        self.fire("Watchdog", "none", hours=90)

    def fire(
        self,
        name: str,
        severity: str,
        /,
        *,
        hours: float = 1,
        receiver: str = "monitoring/phone",
        inhibited: bool = False,
        notes: dict[str, str] | None = None,
        **labels: str,
    ) -> str:
        labels = {"alertname": name, "severity": severity, **labels}
        number = hashlib.sha256(json.dumps(labels, sort_keys=True).encode()).hexdigest()[:16]
        self.held.append(
            {
                "fingerprint": number,
                "labels": labels,
                "annotations": notes or {},
                "startsAt": z(NOW - dt.timedelta(hours=hours)),
                "generatorURL": "https://prometheus.example/graph?g0.expr=up",
                "receivers": [{"name": receiver}],
                "status": {"inhibitedBy": ["x"] if inhibited else [], "silencedBy": []},
            }
        )
        return number

    def clear(self, number: str) -> None:
        self.held = [a for a in self.held if a["fingerprint"] != number]

    def hush(self, by: str, comment: str, hours: int = 24, **match: str) -> str:
        number = f"{len(self.silences) + 1:08x}"
        self.silences[number] = {
            "id": number,
            "status": {"state": "active"},
            "startsAt": z(NOW - dt.timedelta(hours=2)),
            "createdBy": by,
            "comment": comment,
            "endsAt": z(NOW + dt.timedelta(hours=hours)),
            "matchers": [
                {"name": k, "value": v, "isRegex": False, "isEqual": True} for k, v in match.items()
            ],
        }
        return number

    def alerts(self) -> list[dict[str, Any]]:
        for a in self.held:
            a["status"]["silencedBy"] = [
                s["id"]
                for s in self.silences.values()
                if all(a["labels"].get(m["name"], "") == m["value"] for m in s["matchers"])
            ]
        return self.held

    def request(self, method: str, url: str, *, json_body: Any = None, **_: Any) -> Any:
        if self.down:
            raise net.GaveUp("GET", "alertmanager.example", "refused", 2)
        path = url.split("/api/v2/")[1]
        answer: Any = None
        if (method, path) == ("GET", "alerts"):
            answer = self.alerts()
        elif (method, path) == ("GET", "silences"):
            answer = list(self.silences.values())
        elif (method, path) == ("POST", "silences"):
            number = f"{len(self.silences) + 1:08x}"
            self.silences[number] = {"id": number, "status": {"state": "active"}, **json_body}
            answer = {"silenceID": number}
        elif method == "DELETE" and path.startswith("silence/"):
            del self.silences[path.split("/")[1]]
        else:
            raise AssertionError(f"{method} {path} is not a route Klaxon should call")
        return SimpleNamespace(json=lambda: json.loads(json.dumps(answer)))


def group(*alerts: dict[str, Any], key: str = "g1", title: str = "") -> dict[str, Any]:
    """A webhook call as Alertmanager makes it."""
    return {
        "version": "4",
        "groupKey": key,
        "status": "firing" if any(a["status"] == "firing" for a in alerts) else "resolved",
        "receiver": "monitoring/phone",
        "commonAnnotations": {"title": title} if title else {},
        "alerts": list(alerts),
    }


def told(status: str, number: str, notes: dict[str, str] | None = None, /, **labels: str) -> dict:
    return {
        "status": status,
        "fingerprint": number,
        "labels": labels,
        "annotations": notes or {},
        "startsAt": z(NOW),
        "endsAt": z(NOW),
    }


def example(am: Alertmanager) -> dict[str, str]:
    """The board the demo, the screenshots and the phone's fixtures show."""
    runbook = {"runbook_url": "https://runbooks.example/backup"}
    ids = {
        "backup": am.fire(
            "BackupTargetFull",
            "critical",
            hours=0.6,
            notes={
                "summary": "The backup target is nearly full.",
                "description": "94% of vault-02 is used and it fills at 3% a day, so backups"
                " stop in about two days.",
                **runbook,
            },
            instance="vault-02.example",
            job="node",
        ),
        "tunnel": am.fire(
            "TunnelDown",
            "critical",
            hours=3,
            notes={"summary": "The tunnel to the branch office is down."},
            name="branch-office",
        ),
    }
    for hours, room in ((5, "Hallway lamp"), (29, "Garage heater")):
        am.fire(
            "DeviceOffline",
            "warning",
            hours=hours,
            notes={"summary": "The device has not answered for 15 minutes."},
            friendly_name=room,
        )
    am.fire(
        "CertificateExpiring",
        "warning",
        hours=52,
        notes={"summary": "The certificate runs out in 9 days."},
        target="shop.example",
    )
    ids["silenced"] = am.fire(
        "BatteryLow",
        "warning",
        hours=80,
        notes={
            "summary": "The battery is at 9%.",
            "link_url": "https://home.example/config/devices",
            "link_name": "Home Assistant",
        },
        friendly_name="Attic sensor",
    )
    am.hush("Sam", "New battery arrives on Friday", hours=70, friendly_name="Attic sensor")
    ids["ours"] = am.fire(
        "UpdateWaiting",
        "warning",
        hours=20,
        notes={"summary": "A firmware update is waiting."},
        device="switch-04",
    )
    alone = {"alertname": "UpdateWaiting", "severity": "warning", "device": "switch-04"}
    am.hush("Klaxon", "Silenced for 1 day from Klaxon", hours=22, **alone)
    am.fire(
        "RegistryLimitNear",
        "info",
        hours=1,
        receiver="monitoring/null",
        notes={"summary": "Two thirds of today's image pulls are used."},
    )
    return ids
