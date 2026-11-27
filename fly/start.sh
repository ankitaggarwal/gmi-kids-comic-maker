#!/bin/bash
# Fly.io entrypoint: runs the internal API and the website on one machine.
# Starts as root only to make the volume writable, then drops to the unprivileged "app" user.
set -euo pipefail
mkdir -p /app/var/data /app/var/outputs
chown -R app:app /app/var
exec runuser -u app -- bash -c '
  uvicorn api:app --host 127.0.0.1 --port 8000 --no-access-log &
  uvicorn web:app --host 0.0.0.0 --port 8080 --no-access-log &
  wait -n   # if either process dies, exit so Fly restarts the machine
  exit 1'
