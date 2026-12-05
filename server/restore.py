"""Restore a backup archive made by server/backup.py.

  python -m server.restore path/to/tricorder-YYYYMMDD-HHMM.tar.gz [--replace]

Creates the schema if needed, then loads each table's CSV. Without --replace,
rows that already exist (same primary key) are kept and only missing rows are
added. With --replace, the tables are emptied first. Set DATABASE_URL to the
target database (for a drill, point it at a scratch database, not production).
"""
import io
import json
import sys
import tarfile

import psycopg

from .db import TABLES, dsn

KEYS = {"minutes": "(device, ts)", "recordings": "(id)"}


def main(argv) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    replace = "--replace" in argv
    with tarfile.open(argv[0], "r:gz") as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
    manifest = json.loads(files["manifest.json"])
    with psycopg.connect(dsn()) as conn:
        conn.execute(files["schema.sql"].decode())
        for t in TABLES:
            if f"{t}.csv" not in files:
                continue
            if replace:
                conn.execute(f"TRUNCATE {t}")
            conn.execute(f"CREATE TEMP TABLE _r (LIKE {t} INCLUDING DEFAULTS) ON COMMIT DROP")
            with conn.cursor() as cur:
                with cur.copy("COPY _r FROM STDIN WITH (FORMAT csv, HEADER true)") as cp:
                    cp.write(files[f"{t}.csv"])
            added = conn.execute(f"INSERT INTO {t} SELECT * FROM _r ON CONFLICT {KEYS[t]} DO NOTHING").rowcount
            conn.execute("DROP TABLE _r")
            print(f"{t}: {added} rows restored (backup had {manifest['tables'].get(t)})")
        conn.execute("SELECT setval(pg_get_serial_sequence('recordings','id'), coalesce(max(id),1)) FROM recordings")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
