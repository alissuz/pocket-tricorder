"""Database connection pool and schema for the Pocket Tricorder service."""
import os
from psycopg_pool import ConnectionPool

SCHEMA = """
CREATE TABLE IF NOT EXISTS minutes (
    device         text        NOT NULL DEFAULT 'tricorder',
    ts             timestamptz NOT NULL,
    activity_mg    real,
    peak_mg        smallint,
    steps          smallint,
    orange_sec     smallint,
    red_sec        smallint,
    nudges         smallint,
    tempo_hz       real,
    strength_pct   smallint,
    posture_deg    smallint,
    seated         boolean,
    episode_start  boolean,
    standup_alert  boolean,
    muted          boolean,
    grav_x         real,
    grav_y         real,
    grav_z         real,
    received_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (device, ts)
);
CREATE TABLE IF NOT EXISTS recordings (
    id          bigserial PRIMARY KEY,
    device      text        NOT NULL DEFAULT 'tricorder',
    started_at  timestamptz NOT NULL,
    ended_at    timestamptz,
    row_count   integer     NOT NULL,
    marks       integer     NOT NULL DEFAULT 0,
    columns     jsonb       NOT NULL,
    rows        jsonb       NOT NULL,
    note        text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (device, started_at)
);
"""
TABLES = ["minutes", "recordings"]

_pool = None


def dsn() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(dsn(), min_size=1, max_size=4, open=True)
    return _pool


def ensure_schema() -> None:
    with pool().connection() as conn:
        conn.execute(SCHEMA)
