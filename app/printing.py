"""Talk to macOS printing (CUPS). Three modes per printer:

preview – open the PDF in Preview; operator presses ⌘P and picks the saved
          Epson preset (safest while testing; recommended first).
direct  – send straight to the CUPS queue with `lp` (one click, after testing).
files   – only create the files (e.g. to print from another program).
"""
import platform
import shlex
import shutil
import subprocess

IS_MAC = platform.system() == "Darwin"


def list_printers():
    if not shutil.which("lpstat"):
        return []
    try:
        out = subprocess.run(["lpstat", "-e"], capture_output=True, text=True, timeout=5).stdout
        names = [l.strip() for l in out.splitlines() if l.strip()]
        if names:
            return names
        out = subprocess.run(["lpstat", "-p"], capture_output=True, text=True, timeout=5).stdout
        return [l.split()[1] for l in out.splitlines() if l.startswith("printer ")]
    except Exception:
        return []


def open_path(path):
    """Show a file/folder on the Mac (Preview / Finder)."""
    if IS_MAC:
        subprocess.Popen(["open", str(path)])
        return True, "Άνοιξε στο Mac"
    return False, f"(εκτός Mac) αρχείο: {path}"


def send(path, printer_cfg, copies=1):
    mode = printer_cfg.get("mode", "preview")
    if mode == "files":
        return True, f"Δημιουργήθηκε το αρχείο: {path}"
    if mode == "preview":
        if IS_MAC:
            subprocess.Popen(["open", "-a", "Preview", str(path)])
            return True, "Άνοιξε στην Προεπισκόπηση – πατήστε ⌘P και επιλέξτε το αποθηκευμένο preset"
        return False, f"Προεπισκόπηση διαθέσιμη μόνο σε Mac. Αρχείο: {path}"
    queue = printer_cfg.get("queue")
    if not queue:
        return False, "Δεν έχει οριστεί εκτυπωτής (ουρά CUPS) στις Ρυθμίσεις"
    if not shutil.which("lp"):
        return False, "Η εντολή lp δεν υπάρχει σε αυτό το σύστημα"
    cmd = ["lp", "-d", queue, "-n", str(int(copies))]
    cmd += shlex.split(printer_cfg.get("lp_options") or "")
    cmd.append(str(path))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except Exception as e:
        return False, f"Σφάλμα εκτύπωσης: {e}"
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "άγνωστο σφάλμα").strip()
    return True, (r.stdout.strip() or "Στάλθηκε στον εκτυπωτή")
