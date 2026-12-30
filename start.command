#!/bin/bash
# Santa Photo Gifts – εκκίνηση (διπλό κλικ). Κλείσιμο: Ctrl+C ή κλείσιμο του παραθύρου.
cd "$(dirname "$0")" || exit 1
# Missing or incomplete installation (e.g. the program folder was replaced by a new version
# without running install.command): install automatically, then start.
CHECK="import uvicorn, fastapi, PIL, numpy, qrcode, cryptography"
if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c "$CHECK" >/dev/null 2>&1; then
  echo "⚠️  Η εγκατάσταση λείπει ή δεν είναι πλήρης (συμβαίνει μετά από αντικατάσταση του φακέλου με νέα έκδοση)."
  echo "   Ξεκινά αυτόματα η εγκατάσταση. Χρειάζεται internet και 2–5 λεπτά."
  echo ""
  SANTA_FROM_START=1 bash ./install.command || exit 1
  if ! .venv/bin/python -c "$CHECK" >/dev/null 2>&1; then
    echo "❌ Η εγκατάσταση δεν ολοκληρώθηκε. Στείλτε μου το αρχείο install.log από τον φάκελο του προγράμματος."
    read -r -p "Πατήστε Enter για κλείσιμο..."; exit 1
  fi
  echo ""
fi
PORT=$(.venv/bin/python -c "import sys; sys.path.insert(0, '.'); from app import config; print(config.load_settings()['http_port'])")
HTTPS_PORT=$(.venv/bin/python -c "import sys; sys.path.insert(0, '.'); from app import config; print(config.load_settings()['https_port'])")

# stop a previous copy that is still running
for p in "$PORT" "$HTTPS_PORT"; do
  OLD=$(lsof -ti "tcp:$p" -sTCP:LISTEN 2>/dev/null)
  [ -n "$OLD" ] && kill $OLD 2>/dev/null && sleep 1
done

open_windows() {
  for _ in $(seq 1 40); do curl -s -o /dev/null "http://127.0.0.1:$PORT/api/state" && break; sleep 0.5; done
  open "http://127.0.0.1:$PORT/"
  # x position of the second display (the TV), if connected in "extended" mode
  TVX=$(osascript -l JavaScript -e 'ObjC.import("AppKit"); var s=$.NSScreen.screens.js; s.length>1 ? String(s[1].frame.origin.x) : ""' 2>/dev/null)
  if [ -d "/Applications/Google Chrome.app" ]; then
    ARGS=(--user-data-dir="$HOME/.santa-tv-chrome" --no-first-run --app="http://127.0.0.1:$PORT/tv" --disable-session-crashed-bubble)
    if [ -n "$TVX" ]; then ARGS+=(--window-position="${TVX%.*},0" --start-fullscreen); fi
    open -na "Google Chrome" --args "${ARGS[@]}"
  else
    open -a Safari "http://127.0.0.1:$PORT/tv"
    echo "(i) TV: σύρετε το παράθυρο Safari στην τηλεόραση και κάντε διπλό κλικ μέσα στη σελίδα για πλήρη οθόνη."
  fi
}
open_windows &

# keep the Mac awake while the booth is running
caffeinate -dimsu -w $$ &
exec .venv/bin/python run.py
