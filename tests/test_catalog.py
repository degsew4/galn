"""The shared catalog on the server, and the tool that grows it."""
import json
import os
import shutil
import subprocess
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from test_courses import API, user

ROOT = Path(__file__).resolve().parents[1]
FIXED = ROOT / "tests/fixture_content"


def test_every_bundled_course_and_lesson_is_valid():
    from galn import content, teacher
    c = content.Catalog.model_validate_json((ROOT / "content/index.json").read_text(encoding="utf-8")).check()
    assert {(x.field, x.level) for x in c.courses} == {(f.id, lv) for f in c.fields for lv in teacher.LEVELS}
    ready = {(x.id, n) for x in c.courses for n, u in enumerate(x.lessons, 1) if u.ready}
    files = {(p.parent.name, int(p.stem)) for p in (ROOT / "content/lessons").glob("*/*.json")}
    assert ready == files and ready
    for cid, n in ready:
        content.ReadyLesson.model_validate_json((ROOT / f"content/lessons/{cid}/{n}.json").read_text(encoding="utf-8"))


def test_start_a_ready_course():
    s, other = user(), user()
    assert len(requests.get(f"{API}/catalog").json()["courses"]) >= 56  # open to everyone
    assert requests.post(f"{API}/catalog/math-beginner/start").status_code == 401
    cid = s.post(f"{API}/catalog/math-beginner/start").json()["id"]
    assert s.post(f"{API}/catalog/math-beginner/start").json()["id"] == cid  # no duplicates
    assert other.post(f"{API}/catalog/math-beginner/start").json()["id"] != cid
    r = s.post(f"{API}/courses/{cid}/lessons/1/stream").content.decode()
    assert "event: done" in r and "שיטת ה-10%" in r
    assert s.post(f"{API}/courses/{cid}/lessons/1/stream").status_code == 409
    sid = s.get(f"{API}/courses/{cid}").json()["lessons"][0]["session_id"]
    full = s.get(f"{API}/sessions/{sid}")
    assert len(full.json()["practice"]["questions"]) == 5 and '"correct"' not in full.text
    assert len(s.get(f"{API}/cards/due").json()["cards"]) == 6
    assert "event: done" in s.post(f"{API}/courses/{cid}/lessons/2/stream").content.decode()  # the teacher writes this one
    assert s.get(f"{API}/catalog/no-such-course").status_code == 404


def without_ready(c):
    for x in c["courses"]:
        for u in x["lessons"]:
            u["ready"] = False
    return c


def serve(folder):
    h = partial(SimpleHTTPRequestHandler, directory=str(folder))
    h.func.log_message = lambda *a: None
    s = ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_port}"


def test_server_pulls_new_content_and_ignores_broken(tmp_path):
    src = tmp_path / "src"
    shutil.copytree(FIXED, src)
    c = json.loads((src / "index.json").read_text())
    c["version"] += 1
    c["courses"][0]["lessons"][1]["ready"] = True
    (src / "index.json").write_text(json.dumps(c))
    shutil.copy(src / "lessons/cs-beginner/1.json", src / "lessons/math-beginner/2.json")
    server, url = serve(src)
    code = """
import json, pathlib, sys
from galn import content
src, title = pathlib.Path(sys.argv[1]), content.course("math-beginner").lessons[1].title
assert content.ready_lesson("math-beginner", 2, title) is None
assert content.refresh() and not content.refresh()
assert content.ready_lesson("math-beginner", 2, title).content.startswith("אלגוריתם")
assert content.ready_lesson("math-beginner", 2, "another title") is None
c = json.loads((src / "index.json").read_text()); c["version"] += 1; c["courses"][0]["id"] = "../../x"
(src / "index.json").write_text(json.dumps(c))
assert not content.refresh() and content.course("math-beginner")
content._catalog = None
assert content.course("math-beginner").lessons[1].ready  # kept after a restart
"""
    env = {**os.environ, "PYTHONPATH": str(ROOT / "backend"), "UPDATES": "on", "CONTENT_URL": url, "DB_PATH": str(tmp_path / "d/t.db")}
    r = subprocess.run([sys.executable, "-c", code, str(src)], env=env, capture_output=True, text=True, timeout=60)
    server.shutdown()
    assert r.returncode == 0, r.stderr


def test_grow_content(tmp_path):
    folder = tmp_path / "content"
    shutil.copytree(FIXED, folder)
    c = json.loads((folder / "index.json").read_text())
    without_ready(c)["courses"] = c["courses"][:5]
    for i, t in (1, "REJECT"), (2, "FIXABLE"), (3, "FIXABLE LINK"):
        c["courses"][i]["lessons"][0]["title"] = t
    (folder / "index.json").write_text(json.dumps(c))
    r = subprocess.run([sys.executable, str(ROOT / "tools/grow_content.py"), "--courses", "2", "--lessons", "5"],
                       env={**os.environ, "CONTENT_DIR": str(folder)}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    n = json.loads((folder / "index.json").read_text())
    assert n["version"] > c["version"] and len(n["courses"]) == 6  # the second one had the same title, so it was skipped
    assert "not published" in r.stdout and n["courses"][0]["lessons"][0]["ready"] and not n["courses"][1]["lessons"][0].get("ready")
    fixed = json.loads((folder / "lessons" / n["courses"][2]["id"] / "1.json").read_text())
    assert n["courses"][2]["lessons"][0]["ready"] and "(תוקן)" in fixed["content"]  # corrected, checked again, published
    assert not n["courses"][3]["lessons"][0].get("ready") and "new link" in r.stdout  # an invented source is refused


def test_grow_content_with_the_free_gemini_tier(tmp_path):
    folder = tmp_path / "content"
    shutil.copytree(FIXED, folder)
    c = json.loads((folder / "index.json").read_text())
    without_ready(c)["courses"] = [c["courses"][i] for i in (1, 4, 5, 3)]
    c["courses"][1]["lessons"][0]["title"] = "CUT"
    (folder / "index.json").write_text(json.dumps(c))
    env = {**os.environ, "CONTENT_DIR": str(folder), "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "free-key", "GEMINI_WAIT": "0",
           "GEMINI_API_BASE": os.environ["ANTHROPIC_BASE_URL"], "GEMINI_MODELS": "first,second"}

    def run(**over):
        return subprocess.run([sys.executable, str(ROOT / "tools/grow_content.py"), "--courses", "0", "--lessons", "3"],
                              env={**env, **over}, capture_output=True, text=True, timeout=60)
    r = run()
    assert r.returncode == 0, r.stdout + r.stderr
    n = json.loads((folder / "index.json").read_text())
    assert [bool(x["lessons"][0].get("ready")) for x in n["courses"]] == [True, False, True, False]  # a cut answer is not published, and a university course is not touched
    text = json.loads((folder / "lessons" / n["courses"][0]["id"] / "1.json").read_text())["content"]
    assert "מחשבה" not in text and "בלי מקורות מהרשת" in text
    r = subprocess.run([sys.executable, str(ROOT / "tools/grow_content.py"), "--courses", "0", "--only", "no-such-course"], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "added" not in r.stdout
    r = run(GEMINI_MODELS="first")
    assert r.returncode == 0 and "used up" in r.stdout
    r = run(GEMINI_API_KEY="wrong")
    assert r.returncode != 0 and "not valid" in r.stderr and "wrong" not in r.stderr
