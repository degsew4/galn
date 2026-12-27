"""Packs a release: GALN-server.zip and latest.json, next to GALN.apk.  python tools/make_release.py OUT_FOLDER"""
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
out = Path(sys.argv[1])
version = int((ROOT / "VERSION").read_text())
files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\0")
with zipfile.ZipFile(out / "GALN-server.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted(filter(None, files)):
        z.write(ROOT / f, f"galn/{f}")
sha = lambda name: hashlib.sha256((out / name).read_bytes()).hexdigest()
(out / "latest.json").write_text(json.dumps({"version": version, "apk_sha256": sha("GALN.apk"), "server_sha256": sha("GALN-server.zip")}, indent=1))
print((out / "latest.json").read_text())
