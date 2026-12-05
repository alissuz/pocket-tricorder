# Pocket Tricorder cloud (Railway)

Board → iPhone/Mac dashboard (Bluetooth) → **API on Railway → Postgres**, with two backup layers.

- `server/app.py` — FastAPI service. Stores the minute log and live recordings, serves interval summaries, and hosts the dashboard at `/`.
- `server/backup.py` — nightly logical backup (schema + CSV per table, ~5 KB/day compressed) to a **private** GitHub repo or an S3-compatible bucket. Keeps 35 days of dailies plus the 1st of every month forever.
- `server/restore.py` — restores a backup archive (safe to re-run; it never duplicates rows).
- One Docker image, two roles: the web API by default, or the backup job when `ROLE=backup`.

## One-time setup (about 15 minutes)

### 1. Create the project and database
1. Railway → **New Project → Deploy from GitHub repo** → `alissuz/pocket-tricorder`. It builds from the `Dockerfile`. Rename the service to **api**.
2. In the project canvas: **+ Create → Database → PostgreSQL**.

### 2. Configure the API service (`api` → Variables)
| Variable | Value |
|---|---|
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` (reference variable) |
| `API_TOKEN` | a long random string, e.g. from `openssl rand -hex 24` in Terminal. Keep it private; it's the only key to your data. |
| `ALLOWED_ORIGINS` | `https://alissuz.github.io,null` (lets the GitHub Pages copy and a local file on your Mac reach the API) |

Then go to `api` → Settings → **Networking → Generate Domain**, and set **Healthcheck Path** to `/health`.

### 3. Backup layer 1 — Railway volume backups (Pro)
`Postgres` service → **Backups** tab → turn on **Daily, Weekly and Monthly**. Optionally enable point-in-time recovery on the same tab.

### 4. Backup layer 2 — nightly export you control
1. On GitHub, create a **private** repo, e.g. `alissuz/tricorder-backups` (the job refuses to write to a public repo).
2. GitHub → Settings → Developer settings → **Fine-grained token**: repository access = only `tricorder-backups`, permission **Contents: Read and write**.
3. In Railway: **+ Create → GitHub Repo** → `alissuz/pocket-tricorder` again. Rename it **backup**. Variables:

| Variable | Value |
|---|---|
| `ROLE` | `backup` |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` |
| `BACKUP_TARGET` | `github` |
| `GITHUB_REPO` | `alissuz/tricorder-backups` |
| `GITHUB_TOKEN` | the fine-grained token |

4. `backup` → Settings → **Cron Schedule** = `0 8 * * *` (08:00 UTC = 2 am Chicago in winter, 3 am in summer). No domain needed.

To use Cloudflare R2 or S3 instead, set `BACKUP_TARGET=s3`, `S3_BUCKET`, `S3_ENDPOINT`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`.

### 5. Connect the dashboard
Open `https://<your-domain>/` (in Bluefy on iPhone). Under **Day log → Cloud sync**, paste the API token and tap **Test connection**. The address fills itself in on the Railway domain. On GitHub Pages, paste the Railway address too. Every log download now uploads automatically.

## Restore drill (do it once so you know it works)
Download a backup `.tar.gz` from the private repo, then from this repo folder:
```
pip install -r server/requirements.txt
DATABASE_URL=<a scratch database URL, not production> python -m server.restore tricorder-YYYYMMDD-HHMM.tar.gz
```
Add `--replace` to empty the tables before loading.

## API (all `/api/*` routes need `Authorization: Bearer <API_TOKEN>`)
- `GET /health` — liveness (no token)
- `GET /api/ping` — row count and latest minute
- `POST /api/minutes` — `{rows:[{epoch, act, peak, steps, rh, red, nud, tempo, per, pos, flags, gx, gy, gz}]}`; upsert by (device, minute)
- `GET /api/minutes?start=&end=` — epoch seconds, up to 62 days
- `GET /api/summary?day=YYYY-MM-DD&bin=15&tz=America/Chicago` (also `/api/summary.csv`) — gray/orange/red seconds, nudges, nudges/min, avg tempo (weighted by in-rhythm seconds), avg strength, episodes, steps
- `POST /api/recordings` — `{columns, rows}` from the live recorder; `GET /api/recordings`; `GET /api/recordings/{id}.csv`
