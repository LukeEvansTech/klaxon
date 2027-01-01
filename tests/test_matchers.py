"""How a silence's conditions are written: never so that one could be read as two."""

import datetime as dt
import html

import pytest
from klaxon import words

from .estate import NOW, z


def condition(value, name="device", regex=False, equal=True):
    return words.matcher({"name": name, "value": value, "isRegex": regex, "isEqual": equal})


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("switch-04", "switch-04"),
        ("Attic sensor", "Attic sensor"),
        ("https://x.example/a?b", "https://x.example/a?b"),
        (r"C:\logs", r"C:\logs"),  # bare text is never escaped
        ("", "(empty)"),
        ("(empty)", '"(empty)"'),
        ("a, severity = warning", '"a, severity = warning"'),
        ("a,b", '"a,b"'),
        ("a=b", '"a=b"'),
        ('"a"', r'"\"a\""'),
        ('a", site = "b', r'"a\", site = \"b"'),
        ("C:\\a,b\\", r'"C:\\a,b\\"'),
        ("a\nb", r'"a\nb"'),
        (" a ", '" a "'),
        ("Küche, oben", '"Küche, oben"'),
    ],
)
def test_a_value_that_could_read_as_more_than_itself_is_quoted(value, shown):
    assert condition(value) == f"device = {shown}"


def test_a_pattern_and_a_name_are_quoted_only_when_they_must_be():
    assert condition(r"web-\d+|db.*", regex=True) == r"device =~ web-\d+|db.*"
    assert condition(r"web-\d{1,3}", regex=True, equal=False) == r'device !~ "web-\\d{1,3}"'
    assert condition("a", name="k8s.pod/name", equal=False) == "k8s.pod/name != a"
    assert condition("a", name="x = y, z") == '"x = y, z" = a'


def test_one_condition_never_reads_as_two(app, am):
    """The website and the phone both show the text made here."""
    value = "a, severity = warning"
    one = am.fire("Off", "critical", device=value)
    single = am.hush("Sam", "one", hours=5, device=value)
    am.hush("Sam", "two", hours=6, device="a", severity="warning")
    got = [i["matchers"] for i in app.web.get("/api/v1/silences").json()["items"]]
    assert got == ['device = "a, severity = warning"', "device = a, severity = warning"]
    page = html.unescape(app.web.get("/silences").text)
    assert f"<b>{got[0]}</b>" in page and f"<b>{got[1]}</b>" in page
    assert got[0] in html.unescape(app.web.get(f"/alerts/{one}/silences").text)
    # only the words change: a silence is still made with the exact value
    app.web.delete(f"/api/v1/silences/{single}")
    ends = z(NOW + dt.timedelta(hours=4))
    body = {"labels": ["device"], "ends_at": ends, "expected": {"device": value}}
    assert app.web.post(f"/api/v1/alerts/{one}/silences", json=body).status_code == 200
    made = list(am.silences.values())[-1]["matchers"]
    assert made == [{"name": "device", "value": value, "isRegex": False, "isEqual": True}]
