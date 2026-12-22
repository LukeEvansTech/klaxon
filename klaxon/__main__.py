"""python -m klaxon: the pages on :8080, and the history's reader beside them.
python -m klaxon push-test: one fixed alert to every registered phone."""

from __future__ import annotations

import logging
import os
import sys

import uvicorn
from fieldkit import push
from fieldkit.db import DB

from . import config, store
from .web import create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    s = config.load()
    db = DB(s.common.db_path, store.SCHEMA)
    if sys.argv[1:] == ["push-test"]:
        print(push.report(push.test(db, s.common)))
        return
    port = int(os.environ.get("PORT", "8080"))
    # no access log: a phone registers at an address that holds its whole device token
    app = create_app(s, db, start_reading=True)
    uvicorn.run(app, host="0.0.0.0", port=port, access_log=False)  # nosec B104


if __name__ == "__main__":
    main()
