"""Starts GALN and keeps it up to date:  python start.py  [--host 0.0.0.0] [--port 8000]

The first run creates a private environment, installs what is needed and creates .env.
While running, it looks for a new version every six hours. It installs one when no lesson is being written, checks that
the site works, and goes back to the previous version if it does not. UPDATES=off in .env turns this off.
"""
import argparse
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
KEEP = {".env", "data", ".venv", ".git"}  # an update never touches these
EVERY = 6 * 3600


def setting(name: str, default: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    try:
        for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip() or default
    except FileNotFoundError:
        pass
    return default


def install() -> None:
    wanted, stamp = (ROOT / "backend/requirements.txt").read_text(), VENV / "installed.txt"
    if stamp.exists() and stamp.read_text() == wanted:
        return
    print("Installing (about a minute)...", flush=True)
    if not PY.exists():
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    subprocess.run([str(PY), "-m", "pip", "install", "-q", "-r", str(ROOT / "backend/requirements.txt")], check=True)
    stamp.write_text(wanted)


# ---------- the running site ----------

class Site:
    def __init__(self, host: str, port: int):
        self.host, self.port, self.process = host, port, None

    def start(self) -> None:
        self.process = subprocess.Popen([str(PY), "-m", "uvicorn", "--app-dir", str(ROOT / "backend"), "galn.main:app",
                                         "--host", self.host, "--port", str(self.port), "--timeout-graceful-shutdown", "10"])

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(30)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def health(self) -> dict | None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/health", timeout=5) as r:
                return json.load(r)
        except (OSError, ValueError):
            return None

    def works(self, version: int) -> bool:
        for _ in range(60):
            if self.process.poll() is not None:
                return False
            h = self.health()
            if h and h.get("ok") and h.get("version") == version:
                return True
            time.sleep(1)
        return False


# ---------- updates ----------

def version() -> int:
    return int((ROOT / "VERSION").read_text().strip())


def find_update() -> dict | None:
    repo = json.loads((ROOT / "repo.json").read_text(encoding="utf-8"))["repo"]
    base = setting("UPDATE_URL", f"https://github.com/{repo}/releases/latest/download")
    try:
        with urllib.request.urlopen(f"{base}/latest.json", timeout=20) as r:
            info = json.load(r)
        if int(info["version"]) <= version():
            return None
        return {"version": int(info["version"]), "url": f"{base}/GALN-server.zip", "sha256": info["server_sha256"]}
    except (OSError, ValueError, KeyError) as e:
        print(f"No update found ({type(e).__name__}).", flush=True)
        return None


def download(info: dict, folder: Path) -> Path:
    """Fetch and unpack next to the site. Nothing in use is changed yet."""
    archive = folder / "update.zip"
    with urllib.request.urlopen(info["url"], timeout=120) as r, open(archive, "wb") as f:
        shutil.copyfileobj(r, f)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != info["sha256"]:
        raise ValueError("the downloaded file is damaged")
    with zipfile.ZipFile(archive) as z:
        for name in z.namelist():
            parts = PurePosixPath(name).parts
            if parts[0] != "galn" or ".." in parts or "\\" in name or (len(parts) > 1 and parts[1] in KEEP):
                raise ValueError(f"unexpected file in the update: {name}")
        z.extractall(folder)
    if int((folder / "galn/VERSION").read_text()) != info["version"]:
        raise ValueError("the update has the wrong version")
    return folder / "galn"


def swap(new: Path, old: Path) -> None:
    """Move the files in use to `old`, and the files of `new` into place."""
    old.mkdir(parents=True)
    for item in list(ROOT.iterdir()):
        if item.name not in KEEP and item != new.parent:
            shutil.move(str(item), str(old / item.name))
    for item in list(new.iterdir()):
        shutil.move(str(item), str(ROOT / item.name))


def back_up_data() -> None:
    db = Path(setting("DB_PATH", str(ROOT / "data/galn.db")))
    if db.exists():
        source, target = sqlite3.connect(db), sqlite3.connect(db.with_name("before-update.db"))
        source.backup(target)
        source.close()
        target.close()


def update(site: Site) -> bool:
    info = find_update()
    if not info or info["version"] == update.failed:
        return False
    print(f"Updating to version {info['version']}...", flush=True)
    with tempfile.TemporaryDirectory(prefix=".update-", dir=ROOT) as t:
        folder = Path(t)
        try:
            new = download(info, folder)
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            print(f"Update skipped: {e}", flush=True)
            return False
        for _ in range(120):  # up to an hour for lessons in progress to finish
            if not (site.health() or {}).get("busy"):
                break
            time.sleep(30)
        site.stop()
        try:
            back_up_data()
            swap(new, folder / "old")
            install()
            site.start()
            if site.works(info["version"]):
                print(f"Now running version {info['version']}.", flush=True)
                return True
            raise RuntimeError("the new version did not start")
        except Exception as e:
            print(f"Going back to the previous version: {e}", flush=True)
            update.failed = info["version"]  # do not try this one again until the next restart
            site.stop()
            if (folder / "old").exists():
                swap(folder / "old", folder / "bad")
            install()
            site.start()
            if not site.works(version()):
                print("The previous version did not start either. Look at the messages above.", flush=True)
            return False


update.failed = None


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--install", action="store_true", help="only install what is needed, then exit")
    a = p.parse_args()
    if sys.version_info < (3, 11):
        raise SystemExit("GALN needs Python 3.11 or newer: https://www.python.org/downloads/")
    install()
    if a.install:
        return
    if not (ROOT / ".env").exists() and not os.environ.get("JWT_SECRET"):
        subprocess.run([str(PY), str(ROOT / "setup_env.py")], check=True)
    site = Site(a.host, a.port)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    # A folder under git belongs to a developer, who updates it with git.
    updates = setting("UPDATES", "on") == "on" and not (ROOT / ".git").exists()
    try:
        site.start()
        print(f"GALN: http://localhost:{a.port}   (Ctrl+C to stop)", flush=True)
        checked = -EVERY + 15 + time.monotonic()  # first look shortly after starting
        while True:
            time.sleep(2)
            if site.process.poll() is not None:
                sys.exit(site.process.returncode)
            if updates and time.monotonic() - checked > EVERY:
                checked = time.monotonic()
                update(site)
    except KeyboardInterrupt:
        pass
    finally:
        site.stop()


if __name__ == "__main__":
    main()
