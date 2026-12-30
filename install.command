#!/bin/bash
# Santa Photo Gifts – εγκατάσταση (μία φορά, ΜΕ internet)
cd "$(dirname "$0")" || exit 1
LOG="$PWD/install.log"
: > "$LOG"
log() { echo "$@" | tee -a "$LOG"; }
run() { "$@" >> "$LOG" 2>&1; }          # full details go to install.log only
# Explain the most common real causes, read from install.log
diagnose() {
  if grep -qiE "CERTIFICATE_VERIFY_FAILED|SSLError|SSL: |certificate verify failed" "$LOG"; then
    echo "🔎 Πιθανή αιτία: πρόβλημα ασφαλούς σύνδεσης (πιστοποιητικά). Ελέγξτε ότι η ημερομηνία και η ώρα του Mac είναι σωστές"
    echo "   (Ρυθμίσεις συστήματος → Γενικά → Ημερομηνία και ώρα → αυτόματη ρύθμιση) και ξαναδοκιμάστε."
  elif grep -qiE "nodename nor servname|Name or service not known|Temporary failure in name resolution|Failed to establish a new connection|Network is unreachable|timed out|ReadTimeout" "$LOG"; then
    echo "🔎 Πιθανή αιτία: το Mac δεν φτάνει στο pypi.org (δίκτυο, VPN, firewall ή δίκτυο που μπλοκάρει downloads)."
    echo "   Δοκιμάστε άλλο Wi-Fi (π.χ. hotspot κινητού) και ξαναδοκιμάστε."
  elif grep -qiE "ProxyError|407 Proxy" "$LOG"; then
    echo "🔎 Πιθανή αιτία: το δίκτυο χρησιμοποιεί proxy. Δοκιμάστε άλλο δίκτυο (π.χ. hotspot κινητού)."
  elif grep -qiE "Permission denied|Operation not permitted|Read-only file system" "$LOG"; then
    echo "🔎 Πιθανή αιτία: δεν επιτρέπεται εγγραφή στον φάκελο. Μεταφέρετε τον φάκελο του προγράμματος στα «Έγγραφα» και ξαναδοκιμάστε."
  elif grep -qiE "No space left" "$LOG"; then
    echo "🔎 Πιθανή αιτία: δεν υπάρχει ελεύθερος χώρος στον δίσκο."
  elif grep -qiE "Could not find a version|No matching distribution" "$LOG"; then
    echo "🔎 Αιτία: δεν βρέθηκε έτοιμο πακέτο για αυτόν τον συνδυασμό macOS/Python. Στείλτε μου το install.log."
  elif grep -qiE "xcode-select|command line developer tools|xcrun: error" "$LOG"; then
    echo "🔎 Αιτία: η Python του συστήματος χρειάζεται τα Command Line Tools. Εγκαταστήστε την Python 3.12 από το python.org και ξαναδοκιμάστε."
  fi
}

fail() {
  TAIL=$(grep -v "^\[notice\]" "$LOG" | tail -n 15)
  log ""
  log "❌ $1"
  echo ""
  diagnose | tee -a "$LOG"
  echo ""
  echo "---- τελευταίες γραμμές από το install.log ----"
  echo "$TAIL"
  echo ""
  echo "👉 Στείλτε μου το αρχείο install.log (βρίσκεται στον φάκελο του προγράμματος) ή μια φωτογραφία αυτού του παραθύρου."
  read -r -p "Πατήστε Enter για κλείσιμο..."
  exit 1
}

log "🎅 Εγκατάσταση Santa Photo Gifts"
log "   macOS $(sw_vers -productVersion 2>/dev/null) · $(uname -m) · $(date '+%d/%m/%Y %H:%M')"
log ""

# 1. Python
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3.9 python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  log "❌ Δεν βρέθηκε Python 3.9 ή νεότερη."
  log "   Κατεβάστε το «macOS 64-bit universal2 installer» (Python 3.12) από το python.org,"
  log "   εγκαταστήστε το και ξανατρέξτε αυτό το αρχείο."
  open "https://www.python.org/downloads/macos/"
  read -r -p "Πατήστε Enter για κλείσιμο..."
  exit 1
fi
log "✓ Python: $("$PY" --version 2>&1)  ($(command -v "$PY"))"

# 2. Internet (only a hint – pip has its own certificates, so we always try)
if curl -sS -m 20 -o /dev/null https://pypi.org/simple/pip/ >> "$LOG" 2>&1; then
  log "✓ Σύνδεση με pypi.org"
else
  log "(i) Δεν επιβεβαιώθηκε η σύνδεση με pypi.org – συνεχίζω κανονικά"
fi

# 3. Private environment (.venv) – a broken one from an earlier attempt is rebuilt
if [ -x .venv/bin/python ] && ! .venv/bin/python -c 'import sys' >/dev/null 2>&1; then rm -rf .venv; fi
if [ ! -x .venv/bin/python ]; then
  log "… δημιουργία περιβάλλοντος"
  run "$PY" -m venv .venv || fail "Αποτυχία δημιουργίας περιβάλλοντος Python."
fi
log "… ενημέρωση pip"
export PIP_DEFAULT_TIMEOUT=60 PIP_RETRIES=5 PIP_DISABLE_PIP_VERSION_CHECK=1
run .venv/bin/python -m pip install --upgrade pip || fail "Αποτυχία ενημέρωσης του pip."

# 4. Libraries: binary packages only → never compiles, picks the newest version for this macOS
log "… εγκατάσταση βιβλιοθηκών (1–3 λεπτά)"
run .venv/bin/python -m pip install --only-binary=:all: -c constraints.txt -r requirements.txt \
  || fail "Αποτυχία εγκατάστασης βασικών βιβλιοθηκών."
.venv/bin/python -c "import uvicorn, fastapi, PIL, numpy, qrcode, cryptography" >> "$LOG" 2>&1 \
  || fail "Οι βασικές βιβλιοθήκες εγκαταστάθηκαν, αλλά δεν φορτώνουν."
log "✓ Βασικές βιβλιοθήκες"

if run .venv/bin/python -m pip install --only-binary=:all: -c constraints.txt "opencv-python-headless>=4.5" \
   && .venv/bin/python -c "import cv2" >> "$LOG" 2>&1; then
  log "✓ Ανίχνευση προσώπων (OpenCV)"
else
  run .venv/bin/python -m pip uninstall -y opencv-python-headless
  log "(i) Χωρίς ανίχνευση προσώπων για αυτό το macOS – το αυτόματο κάδρο θα κεντράρει. Όλα τα άλλα λειτουργούν."
fi
if run .venv/bin/python -m pip install --only-binary=:all: -c constraints.txt pillow-heif; then
  log "✓ Υποστήριξη HEIC"
else
  log "(i) Χωρίς HEIC – δεν πειράζει, το Safari στέλνει JPEG"
fi
run .venv/bin/python -m pip install --only-binary=:all: -c constraints.txt pytest httpx

# 5. Self test
log ""
log "🔎 Αυτοέλεγχος..."
if .venv/bin/python -m pytest -q -p no:cacheprovider tests 2>&1 | tee -a "$LOG" | tail -n 3; then :; fi
if grep -qE "[0-9]+ passed" "$LOG" && ! grep -qE "[0-9]+ (failed|error)" "$LOG"; then
  log ""
  if [ "$SANTA_FROM_START" = "1" ]; then
    log "✅ Η εγκατάσταση ολοκληρώθηκε. Το πρόγραμμα ξεκινά..."
  else
    log "✅ Η εγκατάσταση ολοκληρώθηκε. Ξεκινήστε με διπλό κλικ στο «start.command»."
    read -r -p "Πατήστε Enter για κλείσιμο..."
  fi
else
  # the libraries are installed and load (checked above): the program can run. Report, do not block.
  log ""
  log "⚠️  Η εγκατάσταση ολοκληρώθηκε, αλλά κάποιος αυτοέλεγχος απέτυχε (λεπτομέρειες στο install.log)."
  log "   Το πρόγραμμα μπορεί να χρησιμοποιηθεί. Στείλτε μου το install.log για να το διορθώσω."
  if [ "$SANTA_FROM_START" != "1" ]; then
    read -r -p "Πατήστε Enter για κλείσιμο..."
  fi
fi
