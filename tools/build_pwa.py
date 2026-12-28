"""Builds the installable app for computers and iPhones: static files for GitHub Pages.  python tools/build_pwa.py OUT"""
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
out = Path(sys.argv[1])
shutil.copytree(ROOT / "frontend", out)
for part in ("android/web", "pwa"):
    shutil.copytree(ROOT / part, out, dirs_exist_ok=True)
shutil.copytree(ROOT / "content", out / "content")
shutil.copy(ROOT / "repo.json", out)
version = int((ROOT / "VERSION").read_text())
(out / "version.json").write_text(json.dumps({"version": version}))

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
       "connect-src 'self' https://api.anthropic.com https://raw.githubusercontent.com; object-src 'none'; base-uri 'none'; form-action 'none'")
page = (out / "index.html").read_text(encoding="utf-8")
assert page.count('src="./app.js"') == 1 and page.count("<title>") == 1
page = page.replace('src="./app.js"', 'src="./boot.js"').replace("<title>", f"""<meta http-equiv="Content-Security-Policy" content="{CSP}">
<link rel="manifest" href="./manifest.webmanifest">
<link rel="apple-touch-icon" href="./icon-180.png">
<title>""")
(out / "index.html").write_text(page, encoding="utf-8")

# Lessons written in advance stay out of the first download; the app fetches each one when it is opened.
files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
files = ["./"] + [f for f in files if f not in ("sw.js", "index.html", "version.json") and not f.startswith("content/lessons/") and not f.endswith("LICENSES.txt")]
digest = hashlib.sha256(b"".join((out / f).read_bytes() for f in ["index.html", *files[1:]])).hexdigest()[:12]
sw = (out / "sw.js").read_text(encoding="utf-8")
(out / "sw.js").write_text(sw.replace("__VERSION__", f"{version}-{digest}").replace("__FILES__", json.dumps(files)), encoding="utf-8")
(out / ".nojekyll").touch()
print(f"version {version}, {len(files)} files")
