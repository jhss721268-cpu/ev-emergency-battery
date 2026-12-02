#!/bin/bash
set -e
cd "$(dirname "$0")"
python3 app.py "$@" &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT
sleep 1
if ! kill -0 "$pid" 2>/dev/null; then wait "$pid"; exit 1; fi
xdg-open http://127.0.0.1:8080 >/dev/null 2>&1 || true
wait "$pid"
