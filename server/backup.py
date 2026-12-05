"""Nightly logical backup of the Tricorder database.

Exports the schema plus every table as CSV (via COPY), bundles them into a
.tar.gz with a manifest, and uploads it to one destination:

  BACKUP_TARGET=github  -> a PRIVATE GitHub repo (GITHUB_TOKEN, GITHUB_REPO="owner/name")
  BACKUP_TARGET=s3      -> any S3-compatible bucket, e.g. Cloudflare R2
                           (S3_BUCKET, S3_ENDPOINT, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY)

Retention: daily backups for BACKUP_KEEP_DAYS (default 35); the backup taken on
the 1st of each month is kept indefinitely. Exits non-zero on failure so the
Railway cron run shows as failed.

Independent of the Postgres server version (no pg_dump needed).
"""
import base64
import io
import json
import os
import sys
import tarfile
from datetime import datetime, timedelta, timezone

import psycopg
import requests

from .db import SCHEMA, TABLES, dsn

PREFIX = "backups"


def build_archive() -> tuple[bytes, dict]:
    now = datetime.now(timezone.utc)
    manifest = {"created_utc": now.isoformat(), "format": 1, "tables": {}}
    buf = io.BytesIO()
    with psycopg.connect(dsn()) as conn, tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(name: str, data: bytes):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = int(now.timestamp())
            tar.addfile(info, io.BytesIO(data))

        add("schema.sql", SCHEMA.encode())
        for t in TABLES:
            out = io.BytesIO()
            with conn.cursor() as cur:
                with cur.copy(f"COPY (SELECT * FROM {t}) TO STDOUT WITH (FORMAT csv, HEADER true)") as cp:
                    for chunk in cp:
                        out.write(chunk)
                n = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            manifest["tables"][t] = n
            add(f"{t}.csv", out.getvalue())
        add("manifest.json", json.dumps(manifest, indent=2).encode())
    return buf.getvalue(), manifest


def key_for(now: datetime) -> str:
    return f"{PREFIX}/{now:%Y/%m}/tricorder-{now:%Y%m%d-%H%M}.tar.gz"


def expired(name: str, keep_days: int, now: datetime) -> bool:
    # name ends with tricorder-YYYYMMDD-HHMM.tar.gz
    try:
        stamp = datetime.strptime(name.rsplit("tricorder-", 1)[1][:13], "%Y%m%d-%H%M").replace(tzinfo=timezone.utc)
    except (IndexError, ValueError):
        return False
    if stamp.day == 1:
        return False                       # monthly keeper
    return now - stamp > timedelta(days=keep_days)


# ---------- GitHub ----------
def gh_headers():
    return {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def gh_upload(key: str, data: bytes, manifest: dict):
    repo = os.environ["GITHUB_REPO"]
    r = requests.get(f"https://api.github.com/repos/{repo}", headers=gh_headers(), timeout=30)
    r.raise_for_status()
    if not r.json().get("private"):
        raise SystemExit(f"Refusing to back up to {repo}: the repo is public. Make it private.")
    r = requests.put(f"https://api.github.com/repos/{repo}/contents/{key}", headers=gh_headers(), timeout=60,
                     json={"message": f"backup {manifest['created_utc']} {manifest['tables']}",
                           "content": base64.b64encode(data).decode()})
    r.raise_for_status()


def gh_list(path=PREFIX):
    repo = os.environ["GITHUB_REPO"]
    r = requests.get(f"https://api.github.com/repos/{repo}/contents/{path}", headers=gh_headers(), timeout=30)
    if r.status_code == 404:
        return []
    r.raise_for_status()
    files = []
    for item in r.json():
        if item["type"] == "dir":
            files += gh_list(item["path"])
        else:
            files.append(item)
    return files


def gh_prune(keep_days: int, now: datetime) -> int:
    repo, n = os.environ["GITHUB_REPO"], 0
    for f in gh_list():
        if expired(f["name"], keep_days, now):
            requests.delete(f"https://api.github.com/repos/{repo}/contents/{f['path']}", headers=gh_headers(),
                            timeout=30, json={"message": f"prune {f['name']}", "sha": f["sha"]}).raise_for_status()
            n += 1
    return n


# ---------- S3 / R2 ----------
def s3():
    import boto3
    return boto3.client("s3", endpoint_url=os.environ.get("S3_ENDPOINT") or None,
                        region_name=os.environ.get("S3_REGION", "auto"))


def s3_upload(key: str, data: bytes, manifest: dict):
    s3().put_object(Bucket=os.environ["S3_BUCKET"], Key=key, Body=data, ContentType="application/gzip",
                    Metadata={"tables": json.dumps(manifest["tables"])})


def s3_prune(keep_days: int, now: datetime) -> int:
    c, bucket, n = s3(), os.environ["S3_BUCKET"], 0
    for page in c.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX + "/"):
        for obj in page.get("Contents", []):
            if expired(obj["Key"], keep_days, now):
                c.delete_object(Bucket=bucket, Key=obj["Key"])
                n += 1
    return n


def main() -> int:
    target = os.environ.get("BACKUP_TARGET", "github").lower()
    keep = int(os.environ.get("BACKUP_KEEP_DAYS", "35"))
    now = datetime.now(timezone.utc)
    data, manifest = build_archive()
    key = key_for(now)
    if target == "github":
        gh_upload(key, data, manifest)
        pruned = gh_prune(keep, now)
    elif target == "s3":
        s3_upload(key, data, manifest)
        pruned = s3_prune(keep, now)
    elif target == "local":                      # for testing
        os.makedirs(os.path.dirname(key), exist_ok=True)
        open(key, "wb").write(data)
        pruned = 0
    else:
        print(f"Unknown BACKUP_TARGET {target!r}", file=sys.stderr)
        return 2
    print(json.dumps({"backup": key, "bytes": len(data), "tables": manifest["tables"], "pruned": pruned}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
