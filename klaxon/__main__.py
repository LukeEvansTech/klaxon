"""python -m klaxon: the pages on :8080, and the history's reader beside them.
python -m klaxon push-test: one fixed alert to every registered phone.
python -m klaxon push-forget DEVICE: remove one, by the characters push-test shows."""

from __future__ import annotations

import os
import sys

import uvicorn
from fieldkit import logs, push
from fieldkit.db import DB

from . import config, store
from .web import create_app


def main() -> None:
    logs.setup()
    s = config.load()
    db = DB(s.common.db_path, store.SCHEMA, store.migrate)
    if sys.argv[1:] == ["push-test"]:
        print(push.report(push.test(db, s.common)))
        return
    if sys.argv[1:2] == ["push-forget"]:
        said = push.forget_device(db, " ".join(sys.argv[2:]))
        print(said)
        sys.exit(0 if said == "removed" else 1)
    port = int(os.environ.get("PORT", "8080"))
    # no access log: a phone registers at an address that holds its whole device token
    app = create_app(s, db, start_reading=True)
    uvicorn.run(app, host="0.0.0.0", port=port, access_log=False, log_config=None)  # nosec B104


if __name__ == "__main__":
    main()
