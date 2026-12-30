"""Klaxon over an invented Alertmanager, for looking at the pages: python scripts/demo.py [port].
A silence made here works, and lasts until it is stopped."""

import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def main() -> None:
    os.environ["KLAXON_DATA"] = tempfile.mkdtemp(prefix="klaxon-demo-")
    import uvicorn
    from fieldkit.db import DB
    from klaxon import alertmanager, config, store
    from klaxon.web import create_app
    from tests.estate import NOW, Alertmanager, example, z

    s = config.load()
    db = DB(s.common.db_path, store.SCHEMA, store.migrate)
    for n, (name, which, began, lasted) in enumerate(
        [
            ("HostDown", "press-01", 6, 1),
            ("DiskSlow", "vault-01", 30, 4),
            ("CertificateExpiring", "mail.example", 200, 26),
            ("DeviceOffline", "Porch light", 260, 0.3),
        ]
    ):
        began_at = NOW - dt.timedelta(hours=began)
        over = alertmanager.stamp(began_at + dt.timedelta(hours=lasted))
        store.record(
            db,
            [
                {
                    "fingerprint": f"{n:016x}",
                    "startsAt": z(began_at),
                    "labels": {"alertname": name, "severity": "warning", "name": which},
                    "annotations": {"summary": f"{which} needed a look."},
                }
            ],
            over,
        )
        store.clear(db, f"{n:016x}", alertmanager.stamp(began_at), over)
    am = Alertmanager()
    example(am)
    alertmanager.net.request = am.request  # type: ignore[assignment]
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    uvicorn.run(create_app(s, db, start_reading=True), port=port)


if __name__ == "__main__":
    main()
