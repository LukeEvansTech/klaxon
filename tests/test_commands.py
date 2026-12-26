"""The commands beside the server: ``push-forget`` removes the one phone it names, or none."""

import pytest
from fieldkit import push
from klaxon import __main__ as cli

FIRST, TWIN, OTHER = "ab" * 32, "ab" * 4 + "ef" * 28, "cd" * 32


def tokens(app):
    return {r["token"] for r in app.db.all("SELECT token FROM fk_devices")}


@pytest.fixture
def run(app, monkeypatch, capsys):
    """Run a command over the app's own database: its exit code and the lines it prints."""

    def never(*_args, **_more):
        raise AssertionError("the command started the server")

    monkeypatch.setattr(cli.logs, "setup", lambda: None)
    monkeypatch.setattr(cli.uvicorn, "run", never)
    monkeypatch.setattr(cli, "create_app", never)
    for token in (FIRST, TWIN, OTHER):
        push.register(app.db, token, "production")

    def command(*argv):
        monkeypatch.setattr(cli.sys, "argv", ["klaxon", *argv])
        with pytest.raises(SystemExit) as ended:
            cli.main()
        return ended.value.code, capsys.readouterr().out.splitlines()

    return command


def test_push_forget_removes_the_one_phone_it_names(app, run):
    assert run("push-forget", OTHER[:8]) == (0, ["removed"])
    assert tokens(app) == {FIRST, TWIN}


@pytest.mark.parametrize(
    "device, why",
    [
        ([FIRST[:8]], "2 phones start with that"),
        (["ffff"], "no phone starts with that"),
        ([FIRST[:10], OTHER[:8]], "no phone starts with that"),
        ([""], "no device given"),
        ([], "no device given"),
    ],
)
def test_push_forget_removes_none_when_not_exactly_one_fits(app, run, device, why):
    code, said = run("push-forget", *device)
    assert code == 1 and len(said) == 1 and why in said[0]
    assert tokens(app) == {FIRST, TWIN, OTHER}
