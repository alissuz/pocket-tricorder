"""Pocket Tricorder API: stores the device's minute log and live recordings,
serves 15-minute summaries, and hosts the dashboard."""
import csv
import hmac
import io
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from .db import ensure_schema, pool

API_TOKEN = os.environ.get("API_TOKEN", "")
STATIC = Path(__file__).parent / "static"
ORIGINS = [o.strip() for o in os.environ.get(
    "ALLOWED_ORIGINS", "https://alissuz.github.io,null").split(",") if o.strip()]

app = FastAPI(title="Pocket Tricorder API", docs_url=None, redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["GET", "POST", "DELETE"],
                   allow_headers=["Authorization", "Content-Type"], max_age=86400)


@app.on_event("startup")
def startup() -> None:
    if not API_TOKEN or len(API_TOKEN) < 16:
        raise RuntimeError("Set API_TOKEN to a random string of at least 16 characters")
    ensure_schema()


def auth(authorization: Optional[str] = Header(None)) -> None:
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not token or not hmac.compare_digest(token, API_TOKEN):
        raise HTTPException(status_code=401, detail="bad or missing token")


# ---------- models ----------
class Minute(BaseModel):
    epoch: int
    act: Optional[float] = None
    peak: Optional[int] = None
    steps: Optional[int] = None
    rh: Optional[int] = None          # orange seconds
    red: Optional[int] = None
    nud: Optional[int] = None
    tempo: Optional[float] = None
    per: Optional[int] = None
    pos: Optional[int] = None         # 255 = not calibrated
    flags: Optional[int] = None
    gx: Optional[float] = None
    gy: Optional[float] = None
    gz: Optional[float] = None


class MinutesIn(BaseModel):
    device: str = "tricorder"
    rows: List[Minute] = Field(..., max_length=20000)


class RecordingIn(BaseModel):
    device: str = "tricorder"
    columns: List[str]
    rows: List[list] = Field(..., max_length=80000)
    note: Optional[str] = None


# ---------- routes ----------
@app.get("/health")
def health():
    with pool().connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/")
def dashboard():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/ping", dependencies=[Depends(auth)])
def ping():
    with pool().connection() as conn:
        n, last = conn.execute("SELECT count(*), max(ts) FROM minutes").fetchone()
    return {"ok": True, "minutes": n, "latest": last.isoformat() if last else None}


UPSERT = """
INSERT INTO minutes (device, ts, activity_mg, peak_mg, steps, orange_sec, red_sec, nudges, tempo_hz,
    strength_pct, posture_deg, seated, episode_start, standup_alert, muted, grav_x, grav_y, grav_z)
VALUES (%s, to_timestamp(%s), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (device, ts) DO UPDATE SET
    activity_mg = EXCLUDED.activity_mg, peak_mg = EXCLUDED.peak_mg, steps = EXCLUDED.steps,
    orange_sec = EXCLUDED.orange_sec, red_sec = COALESCE(EXCLUDED.red_sec, minutes.red_sec),
    nudges = COALESCE(EXCLUDED.nudges, minutes.nudges), tempo_hz = COALESCE(EXCLUDED.tempo_hz, minutes.tempo_hz),
    strength_pct = COALESCE(EXCLUDED.strength_pct, minutes.strength_pct), posture_deg = EXCLUDED.posture_deg,
    seated = EXCLUDED.seated, episode_start = EXCLUDED.episode_start, standup_alert = EXCLUDED.standup_alert,
    muted = EXCLUDED.muted, grav_x = EXCLUDED.grav_x, grav_y = EXCLUDED.grav_y, grav_z = EXCLUDED.grav_z,
    received_at = now()
"""


def _row(device: str, m: Minute):
    f = m.flags or 0
    return (device, m.epoch, m.act, m.peak, m.steps, m.rh, m.red, m.nud, (m.tempo or None), m.per,
            None if m.pos in (None, 255) else m.pos, bool(f & 2), bool(f & 1), bool(f & 4), bool(f & 8),
            m.gx, m.gy, m.gz)


@app.post("/api/minutes", dependencies=[Depends(auth)])
def upload_minutes(body: MinutesIn):
    rows = [_row(body.device, m) for m in body.rows if m.epoch > 1_600_000_000]
    with pool().connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(UPSERT, rows)
    return {"stored": len(rows)}


@app.get("/api/minutes", dependencies=[Depends(auth)])
def get_minutes(start: int = Query(..., description="epoch seconds"), end: int = Query(...),
                device: str = "tricorder"):
    if end - start > 62 * 86400:
        raise HTTPException(400, "range too large (max 62 days)")
    with pool().connection() as conn:
        rows = conn.execute("""
            SELECT extract(epoch FROM ts)::bigint, activity_mg, peak_mg, steps, orange_sec, red_sec, nudges,
                   tempo_hz, strength_pct, coalesce(posture_deg, 255),
                   (episode_start::int) | (seated::int << 1) | (standup_alert::int << 2) | (muted::int << 3),
                   grav_x, grav_y, grav_z
            FROM minutes WHERE device = %s AND ts >= to_timestamp(%s) AND ts < to_timestamp(%s) ORDER BY ts
        """, (device, start, end)).fetchall()
    keys = ["epoch", "act", "peak", "steps", "rh", "red", "nud", "tempo", "per", "pos", "flags", "gx", "gy", "gz"]
    return {"rows": [dict(zip(keys, r)) for r in rows]}


SUMMARY = """
WITH bounds AS (SELECT (%(day)s::date)::timestamp AT TIME ZONE %(tz)s AS d0)
SELECT to_timestamp(floor(extract(epoch FROM ts) / (%(bin)s * 60)) * %(bin)s * 60) AS start,
       count(*)                                                        AS minutes_logged,
       sum(greatest(0, 60 - coalesce(orange_sec, 0) - coalesce(red_sec, 0))) AS gray_sec,
       sum(coalesce(orange_sec, 0))                                    AS orange_sec,
       sum(coalesce(red_sec, 0))                                       AS red_sec,
       sum(coalesce(nudges, 0))                                        AS nudges,
       round(sum(coalesce(nudges, 0))::numeric / count(*), 2)          AS nudges_per_min,
       round((sum(tempo_hz * (orange_sec + red_sec)) FILTER (WHERE tempo_hz > 0)
             / nullif(sum(orange_sec + red_sec) FILTER (WHERE tempo_hz > 0), 0))::numeric, 2) AS avg_tempo_hz,
       round(avg(strength_pct))                                        AS avg_strength_pct,
       sum(episode_start::int)                                         AS episodes,
       sum(coalesce(steps, 0))                                         AS steps
FROM minutes, bounds
WHERE device = %(device)s AND ts >= d0 AND ts < d0 + interval '1 day'
GROUP BY 1 ORDER BY 1
"""


def _summary(day: str, bin: int, tz: str, device: str):
    if bin not in (5, 15, 30, 60):
        raise HTTPException(400, "bin must be 5, 15, 30 or 60")
    with pool().connection() as conn:
        cur = conn.execute(SUMMARY, {"day": day, "bin": bin, "tz": tz, "device": device})
        cols = [c.name for c in cur.description]
        return cols, cur.fetchall()


@app.get("/api/summary", dependencies=[Depends(auth)])
def summary(day: str, bin: int = 15, tz: str = "America/Chicago", device: str = "tricorder"):
    cols, rows = _summary(day, bin, tz, device)
    out = []
    for r in rows:
        d = dict(zip(cols, r))
        d["start"] = d["start"].isoformat()
        out.append({k: (float(v) if hasattr(v, "as_integer_ratio") and not isinstance(v, int) else v) for k, v in d.items()})
    return {"day": day, "bin": bin, "tz": tz, "rows": out}


@app.get("/api/summary.csv", dependencies=[Depends(auth)])
def summary_csv(day: str, bin: int = 15, tz: str = "America/Chicago", device: str = "tricorder"):
    cols, rows = _summary(day, bin, tz, device)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    w.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="summary-{day}-{bin}min.csv"'})


@app.post("/api/recordings", dependencies=[Depends(auth)])
def upload_recording(body: RecordingIn):
    if not body.rows:
        raise HTTPException(400, "empty recording")
    try:
        ms_idx = body.columns.index("ms")
        mark_idx = body.columns.index("mark")
    except ValueError:
        raise HTTPException(400, "columns must include ms and mark")
    started = datetime.fromtimestamp(body.rows[0][ms_idx] / 1000, tz=timezone.utc)
    ended = datetime.fromtimestamp(body.rows[-1][ms_idx] / 1000, tz=timezone.utc)
    marks = sum(1 for r in body.rows if len(r) > mark_idx and r[mark_idx] not in ("", None))
    with pool().connection() as conn:
        rid = conn.execute("""
            INSERT INTO recordings (device, started_at, ended_at, row_count, marks, columns, rows, note)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (device, started_at) DO UPDATE SET ended_at = EXCLUDED.ended_at, row_count = EXCLUDED.row_count,
                marks = EXCLUDED.marks, columns = EXCLUDED.columns, rows = EXCLUDED.rows, note = EXCLUDED.note
            RETURNING id
        """, (body.device, started, ended, len(body.rows), marks, Jsonb(body.columns), Jsonb(body.rows), body.note)).fetchone()[0]
    return {"id": rid, "rows": len(body.rows), "marks": marks}


@app.get("/api/recordings", dependencies=[Depends(auth)])
def list_recordings(device: str = "tricorder"):
    with pool().connection() as conn:
        rows = conn.execute("""SELECT id, started_at, ended_at, row_count, marks, note FROM recordings
                               WHERE device = %s ORDER BY started_at DESC LIMIT 200""", (device,)).fetchall()
    return {"recordings": [{"id": r[0], "started_at": r[1].isoformat(), "ended_at": r[2].isoformat() if r[2] else None,
                            "rows": r[3], "marks": r[4], "note": r[5]} for r in rows]}


@app.get("/api/recordings/{rid}.csv", dependencies=[Depends(auth)])
def recording_csv(rid: int):
    with pool().connection() as conn:
        r = conn.execute("SELECT columns, rows, started_at FROM recordings WHERE id = %s", (rid,)).fetchone()
    if not r:
        raise HTTPException(404, "not found")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(r[0])
    w.writerows(r[1])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="recording-{rid}.csv"'})
