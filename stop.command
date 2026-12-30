#!/bin/bash
cd "$(dirname "$0")" || exit 1
for p in $(.venv/bin/python -c "import sys; sys.path.insert(0, '.'); from app import config; s=config.load_settings(); print(s['http_port'], s['https_port'])"); do
  PIDS=$(lsof -ti "tcp:$p" -sTCP:LISTEN 2>/dev/null); [ -n "$PIDS" ] && kill $PIDS
done
echo "Santa Photo Gifts σταμάτησε."
