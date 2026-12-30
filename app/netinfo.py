"""Find the MacBook's address on the booth Wi-Fi (works without internet)."""
import platform
import socket
import subprocess


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:
        return ""


def lan_ips():
    ips = []
    if platform.system() == "Darwin":
        for iface in ("en0", "en1", "en2", "en3", "en4", "en5"):
            ip = _run(["ipconfig", "getifaddr", iface])
            if ip and ip not in ips:
                ips.append(ip)
    for target in ("192.168.0.1", "10.255.255.255", "172.16.0.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((target, 1))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
        except Exception:
            pass
    return ips


def local_hostname():
    if platform.system() == "Darwin":
        n = _run(["scutil", "--get", "LocalHostName"])
        if n:
            return n + ".local"
    h = socket.gethostname()
    return h if "." in h else h + ".local"


def primary_ip(override=""):
    if override:
        return override
    ips = lan_ips()
    return ips[0] if ips else "127.0.0.1"
