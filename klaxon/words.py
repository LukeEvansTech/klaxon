"""What an alert is called and how it is told: pure functions over Alertmanager's own fields."""

from __future__ import annotations

import json
import re
from typing import Any

SEVERITIES = {  # label: (word, tone), the worst first
    "critical": ("Critical", "bad"),
    "warning": ("Warning", "warn"),
    "info": ("Info", "plain"),
}
# The label that says which one of several alike this is, the most telling first.
WHICH = (
    "friendly_name name appliance loop device host_name cronjob job_name deployment statefulset"
    " daemonset persistentvolumeclaim target site node"
).split()
_POD_ADDRESS = re.compile(r"\d+\.\d+\.\d+\.\d+:\d+")  # the exporter's own, never the subject
# What makes a bare name or value read as another condition or as a quoted one. The name's set is
# Alertmanager's own; a value keeps its inner spaces and a pattern its backslashes.
_ODD_NAME = re.compile(r"""[{}!=~,\\"'`\s]""")
_ODD_VALUE = re.compile(r'[,="\x00-\x1f\x7f]|!~|^\s|\s$')
EMPTY = "(empty)"  # stands for no value; a value spelled so is quoted
NAMED = 5  # how many of a group are named in one notification


def severity(labels: dict[str, str]) -> tuple[str, str]:
    raw = labels.get("severity", "")
    return SEVERITIES.get(raw, (raw.capitalize() or "Alert", "plain"))


def matcher(m: dict[str, Any]) -> str:
    """One condition of a silence, as Alertmanager's own pages write it. A name or value that could
    be read as more than itself is quoted and escaped, as in Alertmanager's own matchers."""
    signs = {(True, False): "=", (False, False): "!=", (True, True): "=~", (False, True): "!~"}
    sign = signs[m.get("isEqual", True), m["isRegex"]]
    name, value = m["name"], m["value"]
    if _ODD_NAME.search(name):
        name = _quoted(name)
    if value == EMPTY or _ODD_VALUE.search(value):
        value = _quoted(value)
    return f"{name} {sign} {value or EMPTY}"


def _quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def rank(labels: dict[str, str]) -> int:
    order = list(SEVERITIES)
    raw = labels.get("severity", "")
    return order.index(raw) if raw in order else len(order)


def which(labels: dict[str, str]) -> str:
    for key in WHICH:
        if labels.get(key):
            return labels[key]
    instance = labels.get("instance", "")
    if instance and not _POD_ADDRESS.fullmatch(instance):
        return instance
    return labels.get("pod") or labels.get("namespace", "")


def said(annotations: dict[str, str]) -> str:
    """The alert's own words, the fullest first."""
    for key in ("description", "summary", "message"):
        if annotations.get(key, "").strip():
            return annotations[key].strip()
    return ""


def report(a: dict[str, Any]) -> str:
    """A shown alert as plain text, to paste somewhere that knows nothing of it. Times stay UTC."""
    silence = a["silence"] or {}
    link = a["link"] or {}
    facts = [
        ("State", a["state_label"]),
        ("Severity", a["severity_label"]),
        ("Started", a["started_at"]),
        ("Cleared", a["ended_at"]),
        ("Silenced until", silence.get("ends_at")),
        ("Silenced by", silence.get("by")),
        ("Silence reason", silence.get("comment")),
        ("Link", link.get("url")),
        ("Runbook", a["runbook_url"]),
        ("Query", a["source_url"]),
    ]
    parts = [
        f"Alert: {a['name']}" + (f" ({a['which']})" if a["which"] else ""),
        a["text"],
        a["summary"] if a["summary"] != a["text"] else "",
        "\n".join(f"{name}: {value}" for name, value in facts if value),
        "Labels:\n" + "\n".join(f"- {one['name']}: {one['value']}" for one in a["labels"]),
    ]
    return "\n\n".join(filter(None, parts))


def notification(group: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]], bool]:
    """The title and body for one webhook call, the alerts it is about, and whether they fire.
    The worst comes first and names the severity.
    A group with one alert still firing is told as firing, about that one."""
    firing = [a for a in group["alerts"] if a["status"] == "firing"]
    about = sorted(firing or group["alerts"], key=lambda a: rank(a["labels"]))
    first = about[0]
    given = group.get("commonAnnotations", {}).get("title", "").strip()
    name = given or first["labels"].get("alertname", "Alert")
    if len(about) > 1:
        name = f"{name} ({len(about)})"
    if not firing:
        title = f"Cleared: {name}"
    elif given:
        title = name  # written to stand by itself
    else:
        title = f"{severity(first['labels'])[0]}: {name}"
    if len(about) == 1:
        facts = [which(first["labels"]), said(first["annotations"])]
        # the words often name it already
        body = facts[1] if facts[0] in facts[1] else " · ".join(f for f in facts if f)
    else:
        names = list(dict.fromkeys(filter(None, (which(a["labels"]) for a in about))))
        more = [f"{len(names) - NAMED} more"] if len(names) > NAMED else []
        body = " · ".join(names[:NAMED] + more) or said(first["annotations"])
    return title, body, about, bool(firing)
