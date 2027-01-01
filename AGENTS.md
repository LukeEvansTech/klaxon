# klaxon agent guide

What Alertmanager says is firing, for one person. `README.md` covers what it does and its settings;
this file holds what the code does not say.

- `klaxon/alertmanager.py` talks to Alertmanager, `words.py` names things (pure functions),
  `store.py` keeps the history, `reports.py` counts it for the Reports page, `board.py` puts them
  together and `web.py` serves the pages, the phone's routes and the webhook. The look, the guard,
  the push and the metrics come from `fieldkit`; change them there, not here.
- It differs from the other fieldkit apps: it has no runs. What stands in for them is the last good
  read, `klaxon_last_success_timestamp_seconds`.
- `firings.search` holds folded text (`fieldkit.find.fold`) and triggers keep `firings_words`, its
  trigram index, in step. `store.migrate` makes the index when the two differ.
- Deployed on the talos-cluster (`kubernetes/apps/custom/klaxon`). The cluster runs the image of a
  `v*` tag: a merge to `main` deploys nothing until a tag is pushed and the pin is bumped.
- Before pushing: `python -m pytest -q`, then black, isort, flake8, pylint, ruff and mypy with the
  configs in `.github/linters/`. `python -m pytest --write-fixtures` rewrites the phone's fixtures;
  format `reports.json` with Prettier, and copy them to `klaxon-ios` when they change.

## Review rules

- **A failed read is never an all-clear.** `/` and `/api/v1/now` answer 502, and no alert is ended
  in the history because of one. An open Now page whose refresh fails, or that nothing has redrawn
  for 30 seconds, hides "Nothing needs you" and the count until a good read redraws it.
- **An alert that is missing has not cleared yet.** An Alertmanager that restarted knows nothing
  for about a minute, so an alert ends after three minutes of unbroken reads without it, at the
  time it was last seen, or at once when Alertmanager's webhook says it resolved.
- **An answer is as old as its question.** A read asked for before a resolution, or before a read
  already kept, must not undo it (`store.ask`). A webhook sent again changes nothing.
- **A notification no phone took is a 5xx.** Alertmanager then tries again, and its failure metric
  is what tells a person that push is broken. Never answer 200 for `off` or `failed`.
- **Alertmanager decides what is sent.** No routing, grouping or repeating is copied here.
- **An alert's page ends only a silence made here for that alert alone.** Any other may cover more, so
  it is ended from the list of silences, which says what it covers.
- **An alert's words and links are another program's**: escaped, and only `http(s)` links are kept.
- **Nothing private in the repository.** No real hostnames, alerts or tokens; tests and the demo
  use the invented ones in `tests/estate.py`.
