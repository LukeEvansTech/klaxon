"""The Now page's own script: what an open page says once it is no longer refreshed.

Node runs the script the page was served with over a stand-in for the few elements it touches."""

import json
import re
import shutil
import subprocess

import pytest
from fieldkit import design

NODE = shutil.which("node")
FAILED = "Could not refresh. Trying again in 5 seconds."
GOOD = "Updates every 5 seconds."

PAGE = """
let clock = 1000000, observed, tick;
Date.now = () => clock;
const board = {}, message = { textContent: "" }, unread = { hidden: true };
let claims = [{ hidden: false }, { hidden: false }];
const known = {
  "#board": board,
  "#unread": unread,
  "[data-runs-refresh] + [role=status]": message,
};
globalThis.document = {
  querySelector: (css) => {
    if (!(css in known)) throw new Error("not on the page: " + css);
    return known[css];
  },
  querySelectorAll: () => claims,
};
globalThis.MutationObserver = class {
  constructor(call) { observed = call; }
  observe() {}
};
globalThis.setInterval = (call) => { tick = call; };
const said = [];
const look = () => said.push([!unread.hidden, claims.every((c) => c.hidden)]);
// As fieldkit does it: a good answer redraws the board, then says so. One mutation batch.
const answer = (text, redrawn) => {
  const records = [];
  if (redrawn) {
    claims = [{ hidden: false }, { hidden: false }];
    records.push({ target: board });
  }
  if (text !== message.textContent) {
    message.textContent = text;
    records.push({ target: message });
  }
  if (records.length) observed(records);
  look();
};
const wait = (seconds) => { clock += seconds * 1000; tick(); look(); };
"""


def played(app, steps):
    """[is the page in doubt, is the all-clear hidden] after each step."""
    page = app.web.get("/").text
    found = re.search(r"<script>(.*?)</script>", page, re.S)
    assert found, "the page has no script of its own"
    code = f"{PAGE}{{{found[1]}}}\n{steps}\nconsole.log(JSON.stringify(said));"
    done = subprocess.run(
        [str(NODE), "-e", code], capture_output=True, text=True, timeout=30, check=False
    )
    assert not done.returncode, done.stderr
    return json.loads(done.stdout)


node = pytest.mark.skipif(not NODE, reason="needs node")
SURE, DOUBT = [False, False], [True, True]


@node
def test_a_failed_refresh_takes_back_the_all_clear_until_one_succeeds(app):
    steps = f"""
      answer("{GOOD}", true); answer("{FAILED}", false); answer("{FAILED}", false);
      answer("{GOOD}", true); answer("{FAILED}", false);"""
    assert played(app, steps) == [SURE, DOUBT, DOUBT, SURE, DOUBT]


@node
def test_a_success_that_left_the_board_alone_is_not_a_recovery(app):
    paused = "Some updates paused while you read."
    steps = f"""
      answer("{FAILED}", false); answer("{paused}", false); answer("{paused}", true);"""
    assert played(app, steps) == [DOUBT, DOUBT, SURE]


@node
def test_a_board_nothing_has_redrawn_goes_stale_whatever_the_reason(app):
    steps = f'wait(20); answer("{GOOD}", true); wait(20); wait(11); answer("{GOOD}", true);'
    assert played(app, steps) == [SURE, SURE, SURE, DOUBT, SURE]


def test_the_page_is_served_with_what_its_script_looks_for(app, am):
    page = app.web.get("/").text
    warning = page[page.index('<div id="unread" hidden>') : page.index('<div id="board"')]
    assert 'role="alert"' in warning and "What is firing now is not known" in warning
    assert re.search(r"<div data-all-clear>\s*<div class=\"state\">\s*<h3>Nothing needs you", page)
    assert re.search(r'data-runs-refresh="/">Refresh now</a>\s*<span role="status"', page)
    assert re.search(r'<div class="page-head">.*?<span class="muted num">0 firing', page, re.S)
    am.fire("TunnelDown", "critical")
    page = app.web.get("/").text
    assert "TunnelDown" in page and "<div data-all-clear>" not in page  # alerts are never hidden


def test_fieldkit_still_says_a_refresh_failed_in_the_words_the_script_knows():
    assert f'say("{FAILED}")' in (design.PATH / "app.js").read_text()
