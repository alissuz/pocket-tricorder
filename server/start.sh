#!/bin/sh
# One image, two roles: the web API (default) or the nightly backup job.
set -e
if [ "$ROLE" = "backup" ]; then
  exec python -m server.backup
fi
exec uvicorn server.app:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
