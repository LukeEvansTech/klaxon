from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from fieldkit.db import DB
from klaxon import alertmanager, board, config, store
from klaxon.web import create_app

from .estate import Alertmanager


@pytest.fixture
def am(monkeypatch):
    fake = Alertmanager()
    monkeypatch.setattr(alertmanager.net, "request", fake.request)
    return fake


@pytest.fixture
def app(tmp_path, monkeypatch, am):  # pylint: disable=unused-argument
    for key, value in {
        "KLAXON_DATA": str(tmp_path),
        "KLAXON_ALERTMANAGER": "http://alertmanager.example",
        "KLAXON_PUBLIC_URL": "https://klaxon.example",
        "KLAXON_ALLOWED_HOSTS": "testserver",
        "KLAXON_TZ": "Europe/London",
        "KLAXON_WATCHDOG": "Watchdog",
    }.items():
        monkeypatch.setenv(key, value)
    s = config.load()
    db = DB(s.common.db_path, store.SCHEMA, store.migrate)
    web = TestClient(create_app(s, db), follow_redirects=False)
    sent = []

    def send(_urls, title, body, link="", _button="", priority=0, **more):
        sent.append(SimpleNamespace(title=title, body=body, link=link, priority=priority, **more))
        return app.answer

    monkeypatch.setattr(board.notify, "send", send)
    app = SimpleNamespace(s=s, db=db, web=web, sent=sent, answer="sent")
    app.now = lambda: web.get("/api/v1/now").json()
    return app


def pytest_addoption(parser):
    parser.addoption("--write-fixtures", action="store_true", help="rewrite the phone's fixtures")
