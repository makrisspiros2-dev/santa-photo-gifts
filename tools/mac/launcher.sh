#!/bin/bash
# Santa Photo Gifts.app – what runs on double-click.
# Starts the program in the background (if it is not already running) and opens the admin page and the TV.
# Everything it needs is inside the app: its own Python and all libraries. No internet, no installation.
# bash 3.2 compatible (the bash that ships with macOS).

CONTENTS="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE="$(cd "$CONTENTS/.." && pwd)"
RES="$CONTENTS/Resources"
PY="$RES/python/bin/python3"
DATA="${SANTA_DATA_DIR:-$HOME/SantaPhotoGifts-Data}"
LOGDIR="$DATA/logs"
LOG="$LOGDIR/app.log"
VERSION="$(cat "$RES/VERSION" 2>/dev/null)"

say() {   # message box in Greek
  osascript -e "display dialog \"$1\" with title \"Santa Photo Gifts\" buttons {\"OK\"} default button 1 with icon ${2:-note}" >/dev/null 2>&1
}

# 1. The app must not run from the read-only copy macOS makes for apps opened straight from «Λήψεις»
case "$BUNDLE" in
  */AppTranslocation/*)
    say "Μεταφέρετε πρώτα την εφαρμογή «Santa Photo Gifts» στον φάκελο «Εφαρμογές» (σύρσιμο με το ποντίκι) και ανοίξτε την από εκεί." caution
    open -R "$BUNDLE" 2>/dev/null
    exit 0 ;;
esac

# 2. The files came from the internet (zip): allow the app's own Python and libraries to run
xattr -dr com.apple.quarantine "$BUNDLE" >/dev/null 2>&1

mkdir -p "$LOGDIR"
# keep the log small
if [ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 2000000 ]; then mv -f "$LOG" "$LOG.old"; fi
echo "==== $(date '+%d/%m/%Y %H:%M:%S') · app v$VERSION · macOS $(sw_vers -productVersion 2>/dev/null) · $BUNDLE" >> "$LOG"

export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PYTHONIOENCODING=utf-8
export SANTA_DATA_DIR="$DATA"
unset PYTHONPATH PYTHONHOME
cd "$RES/app" || exit 1

if [ ! -x "$PY" ]; then
  say "Η εφαρμογή είναι ελλιπής (λείπει η Python). Κατεβάστε την ξανά." stop
  exit 1
fi

PORT=$("$PY" -c "from app import config; print(config.load_settings()['http_port'])" 2>>"$LOG")
HTTPS_PORT=$("$PY" -c "from app import config; print(config.load_settings()['https_port'])" 2>>"$LOG")
if [ -z "$PORT" ]; then
  say "Η Python της εφαρμογής δεν ξεκίνησε. Στείλτε το αρχείο $LOG" stop
  open -R "$LOG" 2>/dev/null
  exit 1
fi
URL="http://127.0.0.1:$PORT"

running_version() {   # version of the program answering on the port, empty if none
  curl -s -m 2 "$URL/api/state" 2>/dev/null | "$PY" -c "import sys, json; print(json.load(sys.stdin).get('version', ''))" 2>/dev/null
}

RUNNING="$(running_version)"
if [ -n "$RUNNING" ] && [ "$RUNNING" != "$VERSION" ]; then
  # an older version (e.g. started with start.command) is still running: stop it
  echo "stopping running v$RUNNING" >> "$LOG"
  for p in "$PORT" "$HTTPS_PORT"; do
    OLD=$(lsof -ti "tcp:$p" -sTCP:LISTEN 2>/dev/null)
    [ -n "$OLD" ] && kill $OLD 2>/dev/null
  done
  sleep 2
  RUNNING=""
fi

if [ -z "$RUNNING" ]; then
  # something that does not answer may still hold the ports
  for p in "$PORT" "$HTTPS_PORT"; do
    OLD=$(lsof -ti "tcp:$p" -sTCP:LISTEN 2>/dev/null)
    [ -n "$OLD" ] && kill $OLD 2>/dev/null && sleep 1
  done
  nohup "$PY" run.py >> "$LOG" 2>&1 < /dev/null &
  SERVER=$!
  # keep the Mac awake while the program runs
  (command -v caffeinate >/dev/null && nohup caffeinate -dimsu -w "$SERVER" >/dev/null 2>&1 &)
  OK=""
  for _ in $(seq 1 90); do
    if curl -s -m 1 -o /dev/null "$URL/api/state"; then OK=1; break; fi
    if ! kill -0 "$SERVER" 2>/dev/null; then break; fi
    sleep 0.5
  done
  if [ -z "$OK" ]; then
    TAIL=$(tail -n 6 "$LOG" | tr '"' "'" | tr '\\' '/')
    say "Το πρόγραμμα δεν ξεκίνησε.\n\n$TAIL\n\nΣτείλτε το αρχείο: $LOG" stop
    open -R "$LOG" 2>/dev/null
    exit 1
  fi
fi

# admin page
open "$URL/"
# TV: Chrome in app mode, full screen on the second display (if the TV is connected in «extended» mode)
TVX=$(osascript -l JavaScript -e 'ObjC.import("AppKit"); var s=$.NSScreen.screens.js; s.length>1 ? String(s[1].frame.origin.x) : ""' 2>/dev/null)
if [ -d "/Applications/Google Chrome.app" ]; then
  ARGS=(--user-data-dir="$HOME/.santa-tv-chrome" --no-first-run --app="$URL/tv" --disable-session-crashed-bubble)
  if [ -n "$TVX" ]; then ARGS+=(--window-position="${TVX%.*},0" --start-fullscreen); fi
  open -na "Google Chrome" --args "${ARGS[@]}"
else
  open -a Safari "$URL/tv"
fi
exit 0
