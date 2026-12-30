"""Build «Santa Photo Gifts.app»: a double-click Mac app with its own Python and every library inside.

Runs on any computer with internet (Linux or Mac); the result needs no internet and no installation.

    python3 tools/build_mac_app.py --out dist [--compile-with /path/to/python3.12]

--target linux builds the same layout with a Linux Python, only to test the app's launcher here.
"""
import argparse
import io
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import VERSION  # noqa: E402

PBS = "https://github.com/astral-sh/python-build-standalone/releases/download/20260718/"
PY_VERSION = "3.12"
PYTHON = {   # relocatable CPython builds (python-build-standalone)
    "mac": PBS + "cpython-3.12.13%2B20260718-x86_64-apple-darwin-install_only_stripped.tar.gz",
    "linux": PBS + "cpython-3.12.13%2B20260718-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
}
WHEEL_PLATFORM = {"mac": "macosx_10_15_x86_64", "linux": "manylinux2014_x86_64"}
# numpy 1.26 + OpenCV 4.6: the newest pair with ready-made Intel packages for macOS 10.15 and later
EXTRA = ["numpy==1.26.4", "opencv-python-headless==4.6.0.66", "pillow-heif"]
APP_FILES = ["app", "config", "static", "run.py"]
APP_NAME = "Santa Photo Gifts"


def download(url, cache):
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / url.rsplit("/", 1)[1].replace("%2B", "+")
    if not f.exists():
        print("  download", f.name)
        with urllib.request.urlopen(url) as r, open(f.with_suffix(".part"), "wb") as out:
            shutil.copyfileobj(r, out)
        f.with_suffix(".part").rename(f)
    return f


def make_icon(dst):
    """AppIcon.icns: the Magic Fix logo on a festive rounded square."""
    from PIL import Image, ImageDraw
    S = 1024
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((40, 40, S - 40, S - 40), radius=200, fill=(255, 248, 236, 255), outline=(212, 175, 55, 255), width=22)
    logo = Image.open(ROOT / "config" / "templates" / "logo.png").convert("RGBA")
    logo.thumbnail((S - 170, S - 170), Image.LANCZOS)
    img.alpha_composite(logo, ((S - logo.width) // 2, (S - logo.height) // 2))
    img.save(dst, sizes=[(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512), (1024, 1024)])


def build(target, out, compile_with):
    cache = out / ".cache"
    app = out / f"{APP_NAME}.app" if target == "mac" else out / f"{APP_NAME}-linux-test.app"
    if app.exists():
        shutil.rmtree(app)
    contents = app / "Contents"
    res = contents / "Resources"
    (contents / "MacOS").mkdir(parents=True)
    res.mkdir(parents=True)

    print("1. Python", PY_VERSION, "for", target)
    with tarfile.open(download(PYTHON[target], cache)) as t:
        t.extractall(res)          # -> Resources/python
    py_root = res / "python"
    # not needed to run the program: save ~40 MB
    for junk in ("lib/python3.12/test", "lib/python3.12/idlelib", "lib/python3.12/tkinter", "lib/python3.12/turtledemo",
                 "lib/python3.12/ensurepip", "lib/python3.12/lib2to3", "share", "include",
                 "lib/tcl9.0", "lib/tk9.0", "lib/tcl8.6", "lib/tk8.6", "lib/itcl4.3.2", "lib/thread3.0.1"):
        shutil.rmtree(py_root / junk, ignore_errors=True)
    site = py_root / "lib" / "python3.12" / "site-packages"
    shutil.rmtree(site, ignore_errors=True)
    site.mkdir()

    print("2. libraries (ready-made packages for", WHEEL_PLATFORM[target] + ")")
    reqs = [l.split("#")[0].strip() for l in (ROOT / "requirements.txt").read_text().splitlines()]
    reqs = [r for r in reqs if r and not r.startswith("numpy")] + EXTRA
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-compile",
                    "--only-binary=:all:", "--platform", WHEEL_PLATFORM[target], "--python-version", PY_VERSION,
                    "--implementation", "cp", "--target", str(site), "-c", str(ROOT / "constraints.txt"), *reqs],
                   check=True)
    shutil.rmtree(site / "bin", ignore_errors=True)
    # not needed at run time: test suites and the face models the program does not use
    for d in [d for d in site.rglob("tests") if d.is_dir()]:
        shutil.rmtree(d, ignore_errors=True)
    for f in (site / "cv2" / "data").glob("*.xml"):
        if f.name != "haarcascade_frontalface_default.xml":
            f.unlink()

    print("3. program files")
    dst = res / "app"
    dst.mkdir()
    for name in APP_FILES:
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, dst / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
        else:
            shutil.copy2(src, dst / name)
    (res / "VERSION").write_text(VERSION)

    if compile_with:
        print("4. pre-compile (faster start)")
        subprocess.run([compile_with, "-m", "compileall", "-q", "-j0", "--invalidation-mode", "unchecked-hash",
                        str(dst), str(site), str(py_root / "lib" / "python3.12")], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print("5. launcher, Info.plist, icon")
    launcher = contents / "MacOS" / "SantaPhotoGifts"
    shutil.copy2(ROOT / "tools" / "mac" / "launcher.sh", launcher)
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    make_icon(res / "AppIcon.icns")
    plist = {
        "CFBundleName": APP_NAME, "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": "gr.magicfix.santaphotogifts",
        "CFBundleExecutable": "SantaPhotoGifts", "CFBundleIconFile": "AppIcon",
        "CFBundlePackageType": "APPL", "CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION,
        "LSMinimumSystemVersion": "10.15", "LSArchitecturePriority": ["x86_64"],
        "NSHighResolutionCapable": True, "LSApplicationCategoryType": "public.app-category.photography",
        "NSHumanReadableCopyright": "Magic Fix · Christmas Village",
    }
    with open(contents / "Info.plist", "wb") as f:
        plistlib.dump(plist, f)
    (contents / "PkgInfo").write_text("APPL????")
    size = sum(f.stat().st_size for f in app.rglob("*") if f.is_file() and not f.is_symlink())
    print(f"✓ {app}  ({size / 1e6:.0f} MB)")
    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT.parent / "dist"))
    ap.add_argument("--target", choices=("mac", "linux"), default="mac")
    ap.add_argument("--compile-with", help="a Python 3.12 to pre-compile the .py files (optional)")
    a = ap.parse_args()
    build(a.target, Path(a.out).resolve(), a.compile_with)
