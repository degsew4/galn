"""The installable app for computers: served from a sub-folder, as on GitHub Pages, then used without the internet, then updated."""
import json
import os
import shutil
import subprocess
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

sync = pytest.importorskip("playwright.sync_api")
CHROME = shutil.which("google-chrome") or shutil.which("chromium")
if not CHROME:
    pytest.skip("Chrome is not installed", allow_module_level=True)
ROOT = Path(__file__).resolve().parents[1]


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def build(tmp_path, version):
    src = tmp_path / "src"
    shutil.rmtree(src, ignore_errors=True)
    src.mkdir()
    for d in ("frontend", "android/web", "pwa", "tools"):
        shutil.copytree(ROOT / d, src / d)
    shutil.copytree(ROOT / "tests/fixture_content", src / "content")
    shutil.copy(ROOT / "repo.json", src)
    (src / "VERSION").write_text(str(version))
    shutil.rmtree(tmp_path / "www/galn", ignore_errors=True)
    subprocess.run([sys.executable, str(src / "tools/build_pwa.py"), str(tmp_path / "www/galn")], check=True, capture_output=True)


def test_install_offline_and_update(tmp_path):
    (tmp_path / "www").mkdir()
    build(tmp_path, 5)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(tmp_path / "www")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://localhost:{server.server_port}/galn/"
    with sync.sync_playwright() as p:
        ctx = p.chromium.launch(executable_path=CHROME).new_context(viewport={"width": 1280, "height": 850}, locale="he-IL")
        ctx.route("https://raw.githubusercontent.com/**", lambda r: r.fulfill(status=404, body=""))

        def ai(route):
            r = requests.post(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages", data=route.request.post_data.encode(), headers={"content-type": "application/json"})
            route.fulfill(status=r.status_code, body=r.content, headers={"content-type": "text/event-stream", "access-control-allow-origin": "*"})
        ctx.route("https://api.anthropic.com/**", ai)
        pg = ctx.new_page()
        errors, outside = [], []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load" not in m.text else None)
        pg.on("response", lambda r: outside.append(r.url) if r.status >= 400 and "localhost" in r.url else None)
        pg.goto(url)
        pg.wait_for_selector("text=אפשר להתחיל מיד")
        for _ in range(100):
            if pg.evaluate("async () => !!(await navigator.serviceWorker.getRegistration())?.active && !!navigator.serviceWorker.controller"):
                break
            pg.wait_for_timeout(100)
        assert not pg.locator("text=עדכון עכשיו").count()  # the first installation is not an update

        problems = ctx.new_cdp_session(pg).send("Page.getInstallabilityErrors")["installabilityErrors"]
        assert [x for x in problems if x["errorId"] != "in-incognito"] == []

        pg.click("text=הגדרות")
        pg.fill("#f-key", "sk-ant-secret-1")
        pg.click("form button.main")
        pg.wait_for_selector("#topic")
        pg.reload()
        pg.wait_for_selector("#topic")
        assert pg.evaluate("GalnPhone.getKey()") == "sk-ant-secret-1"
        raw = pg.evaluate("""() => new Promise((ok) => { const r = indexedDB.open("galn-key"); r.onsuccess = () => {
          const q = r.result.transaction("s").objectStore("s").get("key"); q.onsuccess = () => ok(new TextDecoder("latin1").decode(q.result.data)); }; })""")
        assert "secret" not in raw
        pg.fill("#topic", "פוטוסינתזה")
        pg.click("form button.main")
        pg.wait_for_selector("#ask", timeout=15000)
        assert pg.evaluate("document.fonts.check('16px Assistant')")

        server.shutdown()  # no internet at all
        server.server_close()
        pg.goto(url + "#/library")
        pg.reload()
        pg.click("text=פוטוסינתזה")
        pg.wait_for_selector("#ask")
        pg.goto(url + "#/catalog")
        pg.wait_for_selector("text=56 קורסים")
        assert errors == [] and outside == []

        build(tmp_path, 6)  # a new version is published at the same address
        again = ThreadingHTTPServer(("127.0.0.1", int(url.split(":")[2].split("/")[0])), partial(Quiet, directory=str(tmp_path / "www")))
        threading.Thread(target=again.serve_forever, daemon=True).start()
        pg.goto(url + "#/settings")
        pg.click("text=בדיקת עדכון")
        pg.click("text=עדכון עכשיו", timeout=15000)
        pg.wait_for_selector("text=מותקנת גרסה 1.6")
        pg.goto(url + "#/library")
        pg.wait_for_selector("text=פוטוסינתזה")  # nothing was lost
        assert pg.evaluate("GalnPhone.getKey()") == "sk-ant-secret-1"
        again.shutdown()
