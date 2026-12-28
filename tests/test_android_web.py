"""The Android app's pages, run in desktop Chrome with a stand-in for the phone. The AI is the fake service.
Needs: pip install playwright, and Chrome. Skipped when they are missing."""
import json
import os
import re
import shutil
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import requests

sync = pytest.importorskip("playwright.sync_api")
CHROME = shutil.which("google-chrome") or shutil.which("chromium")
if not CHROME:
    pytest.skip("Chrome is not installed", allow_module_level=True)
ROOT = Path(__file__).resolve().parents[1]
FIXED = ROOT / "tests/fixture_content"
PHONE = """window.GalnPhone = {getKey: () => localStorage.k || "", setKey: (k) => { localStorage.k = k; return true; }, working: (on) => { (window.work ||= []).push(on); },
  share: (t, x) => { window.shared = x; }, print() {}, updateState: () => JSON.stringify(window.upd || {state: "current", installed: 2, version: 0}), checkUpdate() {}, installUpdate: () => { window.installed = true; }, saveFile: (n, c) => { window.saved = c; }, openFile() {}, takeFile: () => window.saved}"""


JAVA = (ROOT / "android/java/app/galn/teacher/MainActivity.java").read_text(encoding="utf-8")
SITE = "https://" + re.search(r'HOST = "([^"]+)"', JAVA)[1]
CSP = "".join(re.findall(r'"([^"]*)"', re.search(r"CSP = (.*?);\n", JAVA, re.S)[1]))  # the same limits as in the app
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2", ".json": "application/json"}


def packed(route):
    """Answers like MainActivity.shouldInterceptRequest."""
    path = urlsplit(route.request.url).path
    name = "index.html" if path == "/" else path.lstrip("/")
    file = next((f for f in (ROOT / "android/web" / name, ROOT / "frontend" / name, FIXED / name.removeprefix("content/") if name.startswith("content/") else ROOT / name) if f.is_file()), None)
    if not file:
        route.fulfill(status=404, body="")
        return
    body = file.read_bytes()
    if name == "index.html":
        body = body.replace(b'src="./app.js"', b'src="./boot.js"')
    route.fulfill(body=body, headers={"content-type": TYPES[file.suffix], "content-security-policy": CSP, "x-content-type-options": "nosniff"})


@pytest.fixture()
def page():
    with sync.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME)
        ctx = browser.new_context(viewport={"width": 390, "height": 800}, locale="he-IL")
        ctx.add_init_script(PHONE)
        pg = ctx.new_page()
        pg.errors, pg.fail, pg.sent = [], None, []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" and "Failed to load" not in m.text else None)

        def ai(route):
            pg.sent.append(json.loads(route.request.post_data))
            if pg.fail:
                status, text = pg.fail
                route.fulfill(status=status, body=json.dumps({"error": {"type": "x", "message": text}}), headers={"access-control-allow-origin": "*"})
                return
            r = requests.post(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages", data=route.request.post_data.encode(), headers={"content-type": "application/json"})
            route.fulfill(status=r.status_code, body=r.content, headers={"content-type": "text/event-stream", "access-control-allow-origin": "*"})

        ctx.route("https://api.anthropic.com/**", ai)
        ctx.route(SITE + "/**", packed)
        pg.slow = 0  # milliseconds before GitHub answers
        pg.remote = {}  # what GitHub answers, by path
        ctx.route("https://raw.githubusercontent.com/**", lambda r: pg.wait_for_timeout(pg.slow) or r.fulfill(json=pg.remote[r.request.url.split("/content/")[1]], headers={"access-control-allow-origin": "*"})
                  if r.request.url.split("/content/")[1] in pg.remote else r.fulfill(status=404, body=""))
        pg.goto(SITE + "/")
        yield pg
        browser.close()


def connect(pg):
    pg.wait_for_selector("text=אפשר להתחיל מיד")  # the app opens on the catalog, with no demand for a key
    pg.click("text=הגדרות")
    pg.fill("#f-key", "sk-ant-test")
    pg.click("form button.main")
    pg.wait_for_selector("#topic")


def test_whole_app(page):
    pg = page
    pg.wait_for_selector("text=אפשר להתחיל מיד")
    pg.click("text=הגדרות")
    pg.wait_for_selector("text=לא חובה")
    pg.fail = (401, "invalid x-api-key")
    pg.fill("#f-key", "bad")
    pg.click("form button.main")
    pg.wait_for_selector("text=המפתח לא מתקבל")
    assert pg.evaluate("GalnPhone.getKey()") == ""  # a bad key is not kept
    pg.fail = None
    pg.fill("#f-key", "sk-ant-test")
    pg.click("form button.main")
    pg.wait_for_selector("#topic")

    pg.fill("#topic", "מבוא לסטטיסטיקה")
    pg.check("input[value=university]")
    pg.check("input[value=course]")
    pg.click("form button.main")
    pg.wait_for_selector(".units", timeout=15000)
    course = pg.url
    for i in range(5):
        pg.click(".unit button.main")
        pg.wait_for_selector("#ask", timeout=15000)
        if i == 0:
            assert pg.locator("math").count() == 4 and pg.locator(".prose a").count() == 4
            pg.fill("#ask", "למה?")
            pg.click(".ask button")
            pg.wait_for_selector(".asked")
            pg.click("text=הכנת מבחן וכרטיסיות")
            pg.wait_for_selector(".q")
            for q in range(5):
                pg.locator(".q").nth(q).locator("input").nth(0).check()
            pg.click("text=בדיקת המבחן")
            pg.wait_for_selector("text=5 מתוך 5")
            pg.click("text=שיתוף")
            shared = pg.evaluate("shared")
            assert "חסר הטיה [1]." in shared and "Statistics [open] textbook 1: https://stats" in shared and "&#" not in shared
            pg.reload()
            pg.wait_for_selector(".asked")  # saved on the phone
        pg.click("text=המשך בקורס")
        pg.wait_for_selector(".units")
    pg.click("text=הכנת המבחן")
    pg.wait_for_selector("#o0", timeout=15000)
    for q in range(6):
        pg.locator("fieldset.q").nth(q).locator("input").nth(0).check()
    pg.fill("#o0", "הוכחה")
    pg.click("text=הגשת המבחן")
    pg.click("dialog button.main")
    pg.wait_for_selector(".grade", timeout=15000)
    assert "77 מתוך 100" in pg.inner_text(".grade")

    base = pg.url.split("#")[0]
    pg.goto(base + "#/cards")
    pg.click("text=הצגת התשובה")
    pg.click("text=זכרתי בקלות")
    pg.wait_for_selector("text=נשארו 5 כרטיסיות")
    # backup, delete, restore
    pg.goto(base + "#/settings")
    pg.click("text=שמירת גיבוי")
    for _ in range(50):  # the app's own security rules block Playwright's wait_for_function
        if pg.evaluate("() => !!window.saved"):
            break
        pg.wait_for_timeout(100)
    assert "sk-ant" not in pg.evaluate("saved")
    pg.goto(course)
    pg.click("text=מחיקת הקורס")
    pg.click("dialog button.main")
    pg.wait_for_selector("text=עוד אין כאן שיעורים")
    pg.goto(base + "#/settings")
    pg.wait_for_selector("text=שחזור מגיבוי")
    pg.evaluate("() => { galnFile(); }")
    pg.click("dialog button.main")
    pg.wait_for_selector("text=הגיבוי שוחזר")
    pg.goto(base + "#/library")
    pg.wait_for_selector("text=ציון 77")
    work = pg.evaluate("work") if pg.evaluate("!!window.work") else []
    assert work.count(True) == work.count(False)
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert pg.errors == []


def test_catalog_works_without_a_key_and_grows_by_itself(page):
    pg = page
    pg.wait_for_selector("text=אפשר להתחיל מיד")
    base = pg.url.split("#")[0]
    pg.goto(base + "#/")  # even an old link to the home page leads to the lessons
    pg.wait_for_selector("text=אפשר להתחיל מיד")
    pg.goto(base + "#/catalog")
    pg.wait_for_selector("text=56 קורסים")
    pg.select_option("#level", "beginner")
    pg.fill("#cq", "מתמטיקה")
    pg.wait_for_selector("text=קורס אחד")
    pg.click("text=מתמטיקה לחיי היומיום")
    pg.click("text=התחלת הקורס")
    pg.click(".unit button.main")
    pg.wait_for_selector("text=שיטת ה-10%")
    assert pg.locator("#ask").count() == 0 and pg.locator("nav >> text=שיעור חדש").count() == 0  # nothing here asks for a key
    assert pg.locator("math").count() > 5 and pg.locator("fieldset.q").count() == 5 and pg.sent == []
    pg.click("text=המשך בקורס")
    pg.wait_for_selector("text=עוד לא מוכן")  # lesson 2 needs the teacher, and says so without a dead button
    assert pg.locator(".unit button").count() == 0
    pg.goto(base + "#/catalog/math-university")
    pg.click("text=התחלת הקורס")
    pg.click(".unit button.main")
    pg.wait_for_selector("text=אפיון האפסילון >> nth=0")
    letters = pg.evaluate("[...document.querySelectorAll('.prose math mi')].map((n) => n.textContent)")
    assert "ℝ" in letters and "ℚ" in letters and "R" not in letters  # blackboard letters, not plain ones
    assert pg.locator("h1").count() == 1 and pg.locator(".formula math, .formula-in math").count() == pg.locator(".formula, .formula-in").count()
    pg.goto(base + "#/library")
    pg.click("text=מתמטיקה לחיי היומיום")
    pg.wait_for_selector(".unit")
    # a new catalog appears on GitHub
    c = json.loads((FIXED / "index.json").read_text(encoding="utf-8"))
    ready = json.loads((FIXED / "lessons/cs-beginner/1.json").read_text(encoding="utf-8"))
    c["version"] += 1
    c["courses"].append({**c["courses"][0], "id": "math-beginner-2", "title": "קורס שהגיע לבד"})
    c["courses"][0]["lessons"][1]["ready"] = True
    pg.remote = {"index.json": c, "lessons/math-beginner/2.json": ready}
    pg.slow = 1500
    pg.reload()
    pg.wait_for_selector("text=עוד לא מוכן")  # drawn before GitHub answered
    pg.click(".unit button.main")  # and drawn again when the new lesson arrived
    pg.slow = 0
    pg.wait_for_selector("text=מה הופך הוראות לאלגוריתם")
    pg.goto(base + "#/catalog")
    pg.fill("#cq", "שהגיע לבד")
    pg.wait_for_selector("text=קורס אחד")
    # a broken one changes nothing, and what was already pulled stays
    pg.remote = {"index.json": {**c, "version": c["version"] + 1, "courses": [{"id": "../x"}]}}
    pg.reload()
    pg.wait_for_timeout(500)
    pg.fill("#cq", "")
    pg.wait_for_selector("text=57 קורסים")
    # a new version of the app
    pg.evaluate("window.upd = {state: 'ready', installed: 2, version: 9}; dispatchEvent(new Event('galn-update'))")
    pg.click("text=עדכון עכשיו")
    assert pg.evaluate("window.installed") is True
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth") and pg.errors == []


def test_failures_are_clear_and_leave_nothing_behind(page):
    pg = page
    connect(pg)
    pg.fail = (400, "Your credit balance is too low to access the Anthropic API.")
    pg.fill("#topic", "נושא")
    pg.click("form button.main")
    pg.wait_for_selector("text=נגמרה היתרה")
    assert pg.input_value("#topic") == "נושא"
    pg.check("input[value=course]")
    pg.click("form button.main")
    pg.wait_for_selector("text=הקורס לא נבנה", timeout=15000)
    pg.goto(pg.url.split("#")[0] + "#/library")
    pg.wait_for_selector("text=עוד אין כאן שיעורים")
    # closed in the middle of the work: the half-made course does not stay "in progress" forever
    pg.evaluate("""new Promise((ok) => { const r = indexedDB.open("galn", 1); r.onsuccess = () => { const t = r.result.transaction("sessions", "readwrite");
      t.objectStore("sessions").put({id: "x", topic: "חצי", status: "pending", action: "learn", level: "beginner", created_at: 1}); t.oncomplete = () => { r.result.close(); ok(); }; }; })""")
    pg.reload()
    pg.wait_for_selector("text=עוד אין כאן שיעורים")


def test_instructions_match_the_server(page, monkeypatch):
    """The phone and the server must teach with the same instructions."""
    import asyncio
    import sys
    sys.path.insert(0, str(ROOT / "backend"))
    from galn import teacher as T

    seen = []

    async def fake(system, messages):
        seen.append((system, messages[0]["content"]))
        raise T.TeacherError("stop")
        yield
    monkeypatch.setattr(T, "_stream", fake)
    monkeypatch.setattr(T.config, "RESEARCH", False)
    s = {"topic": 'נושא "א"', "level": "university", "content": "תוכן"}
    plan = {"title": "קורס", "lessons": [{"title": "א", "goal": "ב"}, {"title": "ג", "goal": "ד"}]}
    opened = [{"prompt": "p", "rubric": ["r"], "model_answer": "m"}] * 2

    async def drain(gen):
        async for _ in gen:
            pass

    async def everything():
        for level in T.LEVELS:
            for work in (lambda: drain(T.lesson("learn", "נושא", level, T.lesson_context({}, plan, 2))), lambda: T.syllabus("נושא", level)):
                try:
                    await work()
                except T.TeacherError:
                    pass
        for work in (lambda: drain(T.lesson("share", "נושא", "beginner")), lambda: drain(T.answer(s, [], "שאלה")), lambda: T.practice(s),
                     lambda: T.exam(plan, "university", ["א", "ב"]), lambda: T.grade(opened, ["1", "2"], "university")):
            try:
                await work()
            except T.TeacherError:
                pass
    worker = threading.Thread(target=lambda: asyncio.run(everything()))  # the browser already uses this thread's loop
    worker.start()
    worker.join()
    page.wait_for_selector("text=אפשר להתחיל מיד")  # the app has finished starting
    page.fail = (400, "stop")
    page.evaluate("""async ([s, plan, open]) => {
      const T = await import("/teacher.js"), on = {text() {}, status() {}}, go = (f) => f().catch(() => {});
      T.configure({research: false, key: "x"});
      for (const l of Object.keys(T.LEVELS)) { await go(() => T.lesson("learn", "נושא", l, T.lessonContext(plan, 2), on)); await go(() => T.syllabus("נושא", l)); }
      await go(() => T.lesson("share", "נושא", "beginner", "", on)); await go(() => T.answer(s, [], "שאלה", on.text)); await go(() => T.practice(s));
      await go(() => T.exam(plan, "university", ["א", "ב"])); await go(() => T.grade(open, ["1", "2"], "university"));
    }""", [s, plan, opened])
    phone = [(b["system"], b["messages"][0]["content"]) for b in page.sent]
    assert len(phone) == len(seen) == 13
    for (ps, pc), (ss, sc) in zip(phone, seen):
        assert ps == ss
        assert pc == sc or json.loads(pc) == json.loads(sc)
