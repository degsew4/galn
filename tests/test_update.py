"""start.py replaces a running site with a new version, and goes back when the new one is broken."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

from test_catalog import serve

ROOT = Path(__file__).resolve().parents[1]
PARTS = ["backend", "frontend", "content", "start.py", "setup_env.py", "VERSION", "repo.json"]
CODE = """
import sys, json
import start
site = start.Site("127.0.0.1", 8093)
start.install = lambda: None   # the packages are already here
start.PY = sys.executable
try:
    site.start()
    assert site.works(start.version())
    out = []
    for _ in range(int(sys.argv[1])):
        out.append([start.update(site), start.version(), site.health()["version"]])
finally:
    site.stop()
print(json.dumps(out))
"""


def publish(folder, version, *, broken=False, damaged=False, evil=False):
    folder.mkdir(exist_ok=True)
    path = folder / "GALN-server.zip"
    with zipfile.ZipFile(path, "w") as z:
        for part in PARTS:
            src = ROOT / part
            for f in ([src] if src.is_file() else [x for x in src.rglob("*") if x.is_file() and "__pycache__" not in x.parts]):
                data = f.read_bytes()
                if part == "VERSION":
                    data = str(version).encode()
                if broken and f.name == "main.py":
                    data = b"raise RuntimeError('broken release')"
                z.writestr(f"galn/{f.relative_to(ROOT).as_posix()}", data)
        if evil:
            z.writestr("galn/.env", "JWT_SECRET=stolen")
    sha = "0" * 64 if damaged else hashlib.sha256(path.read_bytes()).hexdigest()
    (folder / "latest.json").write_text(json.dumps({"version": version, "server_sha256": sha, "apk_sha256": ""}))


def test_update_and_rollback(tmp_path):
    site, releases = tmp_path / "galn", tmp_path / "releases"
    site.mkdir()
    for p in PARTS:
        (shutil.copytree if (ROOT / p).is_dir() else shutil.copy)(ROOT / p, site / p)
    (site / "VERSION").write_text("5")
    (site / "old_file.txt").write_text("removed in the new version")
    (site / ".env").write_text("JWT_SECRET=" + "k" * 40 + "\nPUBLIC_URL=http://localhost:8093\n")
    env = {k: v for k, v in os.environ.items() if k not in ("DB_PATH", "JWT_SECRET", "PUBLIC_URL", "UPDATES")}
    publish(releases, 6)
    server, url = serve(releases)
    env |= {"UPDATE_URL": url, "CONTENT_URL": url}

    def run(times=1):
        r = subprocess.run([sys.executable, "-c", CODE, str(times)], cwd=site, env=env, capture_output=True, text=True, timeout=200)
        assert r.returncode == 0, r.stdout + r.stderr
        return json.loads(r.stdout.strip().splitlines()[-1])

    secret = (site / ".env").read_text()
    assert run(2) == [[True, 6, 6], [False, 6, 6]]  # updated once, then nothing newer
    assert not (site / "old_file.txt").exists() and (site / ".env").read_text() == secret
    db = sqlite3.connect(site / "data/galn.db")
    db.execute("INSERT INTO users VALUES('u','u@galn.test','n','x','user',0,1)")
    db.commit()
    publish(releases, 7, broken=True)
    assert run(2) == [[False, 6, 6], [False, 6, 6]]  # went back, still running, and does not try again
    publish(releases, 8, damaged=True)
    assert run() == [[False, 6, 6]]
    publish(releases, 9, evil=True)
    assert run() == [[False, 6, 6]] and (site / ".env").read_text() == secret
    publish(releases, 10)
    assert run() == [[True, 10, 10]]
    assert db.execute("SELECT COUNT(*) FROM users WHERE id='u'").fetchone() == (1,)
    assert (site / "data/before-update.db").exists() and not list(site.glob(".update-*"))
    server.shutdown()
