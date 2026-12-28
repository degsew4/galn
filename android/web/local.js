// Runs GALN on the phone itself: answers the same requests as the server, and keeps everything in this device's storage.
import * as teacher from "./teacher.js";

const phone = window.GalnPhone; // the Android side, see MainActivity.java
const TABLES = ["sessions", "courses", "exams", "cards", "results"];
const now = () => Date.now() / 1000;
const newId = () => crypto.randomUUID().replace(/-/g, "");
const fail = (status, detail) => { throw { status, detail }; };

// ---------- storage ----------

const database = new Promise((resolve, reject) => {
  const r = indexedDB.open("galn", 1);
  r.onupgradeneeded = () => TABLES.forEach((t) => r.result.createObjectStore(t, { keyPath: "id" }));
  r.onsuccess = () => resolve(r.result);
  r.onerror = () => reject(r.error);
});
async function tx(mode, work, tables = TABLES) {
  const t = (await database).transaction(tables, mode, { durability: "strict" });
  const finished = new Promise((resolve, reject) => { t.oncomplete = resolve; t.onerror = t.onabort = () => reject(t.error); });
  const out = work((name) => t.objectStore(name));
  await finished;
  return out && "result" in out ? out.result : out;
}
const get = (table, id) => tx("readonly", (s) => s(table).get(id), [table]);
const all = (table) => tx("readonly", (s) => s(table).getAll(), [table]);
const put = (table, ...rows) => tx("readwrite", (s) => { rows.forEach((r) => s(table).put(r)); }, [table]);
/** Changes a row only if it is still there, so finishing work never brings back something deleted. */
const patch = (table, id, change) => tx("readwrite", (s) => {
  const r = s(table).get(id);
  r.onsuccess = () => { if (r.result) s(table).put({ ...r.result, ...change }); };
}, [table]);
async function remove(sessionIds, courseId) {
  const [cards, results, exams] = await Promise.all([all("cards"), all("results"), all("exams")]);
  const gone = new Set(sessionIds);
  await tx("readwrite", (s) => {
    sessionIds.forEach((id) => s("sessions").delete(id));
    cards.filter((c) => gone.has(c.session_id)).forEach((c) => s("cards").delete(c.id));
    results.filter((r) => gone.has(r.session_id)).forEach((r) => s("results").delete(r.id));
    if (courseId) { exams.filter((e) => e.course_id === courseId).forEach((e) => s("exams").delete(e.id)); s("courses").delete(courseId); }
  });
}
/** Work cut off when the app was closed cannot continue, so it is cleared and can be asked for again. */
async function recover() {
  const [sessions, courses, exams] = await Promise.all([all("sessions"), all("courses"), all("exams")]);
  await tx("readwrite", (s) => {
    sessions.filter((x) => x.status === "pending").forEach((x) => s("sessions").delete(x.id));
    courses.filter((x) => x.status === "pending").forEach((x) => s("courses").put({ ...x, status: "failed" }));
    exams.filter((x) => x.status === "pending").forEach((x) => s("exams").delete(x.id));
    exams.filter((x) => x.status === "grading").forEach((x) => s("exams").put({ ...x, status: "ready" }));
  });
}

// ---------- settings ----------

const prefs = () => { try { return JSON.parse(localStorage.getItem("settings")) || {}; } catch { return {}; } };
let key = "";
function loadSettings() {
  key = phone.getKey();
  const p = prefs();
  teacher.configure({ key, model: p.model || "claude-opus-5-6", research: p.research !== false });
}
const needKey = () => { if (!key) fail(503, "זה דורש מורה מחובר. אפשר לחבר אותו בהגדרות, או ללמוד שיעורים מוכנים מהקטלוג."); };

// ---------- the shared catalog ----------

// A copy is packed in the app. A newer one is pulled from GitHub, so new courses arrive without a new version of the app.
const packed = async (path) => { const r = await fetch(path); if (!r.ok) throw new Error(path); return r.json(); };
const REMOTE = `https://raw.githubusercontent.com/${(await packed("./repo.json")).repo}/main/content`;
const text = (x) => typeof x === "string" && x.trim() !== "", ID = /^[a-z0-9]+(-[a-z0-9]+)*$/;
const validCatalog = (c) => Number.isInteger(c?.version) && Array.isArray(c.fields) && c.fields.every((f) => text(f.id) && text(f.name)) && Array.isArray(c.courses)
  && new Set(c.courses.map((x) => x.id)).size === c.courses.length
  && c.courses.every((x) => ID.test(x.id) && c.fields.some((f) => f.id === x.field) && teacher.LEVELS[x.level] && text(x.title) && text(x.description)
    && Array.isArray(x.prerequisites) && Array.isArray(x.outcomes) && Array.isArray(x.lessons) && x.lessons.length >= 4 && x.lessons.every((l) => text(l.title) && text(l.goal)));
let catalog = await packed("./content/index.json"), pulledAt = 0;

async function fromStore(path) { const r = await (await caches.open("content")).match(`/pulled/${path}`); return r ? r.json() : null; }
async function pull(path, valid) {
  const r = await fetch(`${REMOTE}/${path}`, { cache: "no-cache", signal: AbortSignal.timeout(20000) });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  const data = await r.json();
  if (!valid(data)) throw new Error(`${path}: not valid`);
  await (await caches.open("content")).put(`/pulled/${path}`, new Response(JSON.stringify(data)));
  return data;
}
try { const kept = await fromStore("index.json"); if (kept && validCatalog(kept) && kept.version > catalog.version) catalog = kept; } catch (e) { console.warn(e); }
async function refreshCatalog() {
  if (Date.now() - pulledAt < 6 * 3600e3) return;
  pulledAt = Date.now();
  try { const c = await pull("index.json", validCatalog); if (c.version > catalog.version) { catalog = c; dispatchEvent(new Event("galn-catalog")); } } catch (e) { pulledAt = 0; console.info("no catalog update", e.message); }
}
function isReady(c, n) {
  const u = c.catalog_id && catalog.courses.find((k) => k.id === c.catalog_id)?.lessons[n - 1];
  return !!u?.ready && u.title === c.plan.lessons[n - 1].title;
}
async function readyLesson(c, n) {
  if (!isReady(c, n)) return null;
  const x = catalog.courses.find((k) => k.id === c.catalog_id);
  const path = `lessons/${x.id}/${n}.json`;
  for (const get of [() => fromStore(path), () => packed(`./content/${path}`), () => pull(path, teacher.validLesson)]) {
    try { const l = await get(); if (l && teacher.validLesson(l)) return l; } catch { /* try the next place */ }
  }
  return null;
}

// ---------- background work ----------

let jobs = 0;
/** Tells Android that work is under way, so it is not stopped when the person switches to another app. */
async function busy(work) {
  if (jobs++ === 0) phone.working(true);
  try { return await work(); } finally { if (--jobs === 0) phone.working(false); }
}
const problem = (e) => { if (!(e instanceof teacher.TeacherError)) console.error(e); return e instanceof teacher.TeacherError ? e.message : "משהו השתבש. נסו שוב."; };
function background(table, id, failed, work) {
  busy(async () => {
    try { await patch(table, id, await work()); } catch (e) { await patch(table, id, { status: failed, problem: problem(e) }); }
  }).catch((e) => console.error(e));
}

// ---------- reading ----------

const own = async (table, id, missing) => (await get(table, id)) || fail(404, missing);
const session = (id) => own("sessions", id, "השיעור לא נמצא");
async function finished(id) {
  const s = await session(id);
  if (s.status !== "done") fail(409, "השיעור עוד נכתב. נסו שוב בעוד רגע.");
  return s;
}
const newCards = (s) => s.practice.cards.map((c) => ({ id: newId(), session_id: s.id, topic: s.topic, ...c, days: 0, ease: 2.5, due_at: now() }));
const quizView = (s) => s.practice && { questions: s.practice.questions.map(({ prompt, options }) => ({ prompt, options })), cards: s.practice.cards.length };
const best = (results, id) => results.filter((r) => r.session_id === id).reduce((m, r) => Math.max(m ?? 0, Math.floor((r.score * 100) / r.total)), null);
const newest = (a, b) => b.created_at - a.created_at;
const dayKey = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;

async function stats() {
  const [sessions, results, cards] = await Promise.all([all("sessions"), all("results"), all("cards")]);
  const done = sessions.filter((s) => s.status === "done"), days = new Set([...done, ...results].map((x) => dayKey(new Date(x.created_at * 1000))));
  const day = new Date();
  if (!days.has(dayKey(day))) day.setDate(day.getDate() - 1); // today is not over yet, so the streak still stands
  let streak = 0;
  while (days.has(dayKey(day))) { streak++; day.setDate(day.getDate() - 1); }
  return { lessons: done.length, streak, cards_due: cards.filter((c) => c.due_at <= now()).length,
    quiz_average: results.length ? Math.round(results.reduce((n, r) => n + (r.score * 100) / r.total, 0) / results.length) : null };
}

async function courseView(id) {
  const c = await own("courses", id, "הקורס לא נמצא");
  if (c.status !== "done") return c;
  const [sessions, results, exams] = await Promise.all([all("sessions"), all("results"), all("exams")]);
  const lessons = c.plan.lessons.map((u, i) => {
    const s = sessions.find((x) => x.course_id === id && x.lesson_no === i + 1);
    return { ...u, session_id: s?.id, status: s?.status, best_score: s ? best(results, s.id) : null, ready: isReady(c, i + 1) };
  });
  return { ...c, ...c.plan, lessons, exams: exams.filter((e) => e.course_id === id && e.status !== "failed").sort(newest) };
}

async function examView(id) {
  const e = await own("exams", id, "המבחן לא נמצא"), { plan } = await own("courses", e.course_id, "הקורס לא נמצא");
  return { ...e, ...e.questions, title: plan.title };
}

// ---------- requests ----------

const ROUTES = [
  ["GET", "/pricing", () => ({ payments: false, prices: {}, teacher_ready: !!key })],
  ["GET", "/auth/me", () => ({ name: "", role: "user" })],
  ["GET", "/stats", stats],
  ["GET", "/sessions", async (_, __, q) => {
    const [sessions, results] = await Promise.all([all("sessions"), all("results")]), find = (q.get("q") || "").toLowerCase();
    return sessions.filter((s) => !s.course_id && s.topic.toLowerCase().includes(find)).sort(newest).map((s) => ({ ...s, best_score: best(results, s.id) }));
  }],
  ["GET", "/sessions/:id", async ([id]) => { const s = await session(id); return { ...s, practice: quizView(s) }; }],
  ["DELETE", "/sessions/:id", async ([id]) => { await finished(id); await remove([id]); return {}; }],
  ["POST", "/sessions/:id/practice", async ([id]) => {
    const s = await finished(id);
    if (!s.practice) {
      needKey();
      try {
        await busy(async () => {
          s.practice = await teacher.practice(s);
          await patch("sessions", id, { practice: s.practice });
          await put("cards", ...newCards(s));
        });
      } catch (e) { fail(502, problem(e)); }
    }
    return quizView(s);
  }],
  ["POST", "/sessions/:id/quiz", async ([id], { answers }) => {
    const { practice } = await finished(id);
    const results = practice.questions.map((q, i) => ({ right: answers[i] === q.correct, correct: q.correct, explanation: q.explanation }));
    const score = results.filter((r) => r.right).length;
    await put("results", { id: newId(), session_id: id, score, total: results.length, created_at: now() });
    return { score, total: results.length, results };
  }],
  ["GET", "/cards/due", async () => {
    const cards = (await all("cards")).sort((a, b) => a.due_at - b.due_at);
    return { cards: cards.filter((c) => c.due_at <= now()).slice(0, 30), next_due: cards[0]?.due_at };
  }],
  ["POST", "/cards/:id/review", async ([id], { grade }) => {
    let { days, ease } = await own("cards", id, "הכרטיסייה לא נמצאה"), wait = 600;
    if (grade === "again") { days = 0; ease = Math.max(1.3, ease - 0.2); } else {
      if (grade === "easy") { ease = Math.min(3, ease + 0.1); days = days === 0 ? 4 : days * ease * 1.3; } else days = days === 0 ? 1 : days < 3 ? 3 : days * ease;
      days = Math.min(days, 365);
      wait = days * 86400;
    }
    await patch("cards", id, { days, ease, due_at: now() + wait });
    return {};
  }],
  ["GET", "/catalog", () => ({ fields: catalog.fields, courses: catalog.courses.map((c) => ({ ...c, lessons: c.lessons.length, ready: c.lessons.filter((l) => l.ready).length })) })],
  ["GET", "/catalog/:id", ([id]) => catalog.courses.find((c) => c.id === id) || fail(404, "הקורס לא נמצא בקטלוג")],
  ["POST", "/catalog/:id/start", async ([id]) => {
    const x = catalog.courses.find((c) => c.id === id) || fail(404, "הקורס לא נמצא בקטלוג"), have = (await all("courses")).find((c) => c.catalog_id === id);
    if (have) return { id: have.id };
    const { title, description, prerequisites, outcomes } = x, lessons = x.lessons.map((l) => ({ title: l.title, goal: l.goal }));
    const c = { id: newId(), catalog_id: id, topic: title, level: x.level, status: "done", created_at: now(), plan: { title, description, prerequisites, outcomes, lessons } };
    await put("courses", c);
    return { id: c.id };
  }],
  ["GET", "/courses", async () => {
    const [courses, sessions, exams] = await Promise.all([all("courses"), all("sessions"), all("exams")]);
    return courses.filter((c) => c.status !== "failed").sort(newest).map((c) => ({ ...c, title: c.plan?.title || c.topic, lessons: c.plan?.lessons.length || 0,
      done: sessions.filter((s) => s.course_id === c.id && s.status === "done").length,
      best_exam: exams.filter((e) => e.course_id === c.id && e.status === "graded").reduce((m, e) => Math.max(m ?? 0, e.score), null) }));
  }],
  ["POST", "/courses", async (_, { topic, level }) => {
    needKey();
    const c = { id: newId(), topic, level, status: "pending", created_at: now() };
    await put("courses", c);
    background("courses", c.id, "failed", async () => ({ plan: await teacher.syllabus(topic, level), status: "done" }));
    return { id: c.id };
  }],
  ["GET", "/courses/:id", ([id]) => courseView(id)],
  ["DELETE", "/courses/:id", async ([id]) => {
    const c = await courseView(id);
    if (c.status === "pending" || c.lessons?.some((l) => l.status === "pending") || c.exams?.some((e) => ["pending", "grading"].includes(e.status))) fail(409, "המורה עוד עובד על הקורס הזה. נסו שוב בעוד רגע.");
    await remove((c.lessons || []).map((l) => l.session_id).filter(Boolean), id);
    return {};
  }],
  ["POST", "/courses/:id/exam", async ([id]) => {
    needKey();
    const c = await courseView(id), current = c.exams.find((e) => e.status !== "graded");
    if (current) return { id: current.id };
    if (c.lessons.some((l) => l.status !== "done")) fail(400, "המבחן נפתח אחרי שלומדים את כל השיעורים בקורס");
    const texts = (await Promise.all(c.lessons.map((l) => session(l.session_id)))).map((s) => s.content);
    const e = { id: newId(), course_id: id, status: "pending", score: null, created_at: now() };
    await put("exams", e);
    background("exams", e.id, "failed", async () => ({ questions: await teacher.exam(c.plan, c.level, texts), status: "ready" }));
    return { id: e.id };
  }],
  ["GET", "/exams/:id", ([id]) => examView(id)],
  ["POST", "/exams/:id/submit", async ([id], answers) => {
    needKey();
    const e = await own("exams", id, "המבחן לא נמצא"), { level } = await own("courses", e.course_id, "הקורס לא נמצא");
    if (e.status !== "ready") fail(409, "המבחן הזה כבר הוגש");
    await patch("exams", id, { status: "grading", answers });
    background("exams", id, "ready", async () => {
      const { grades } = await teacher.grade(e.questions.open, answers.open, level);
      answers.open.forEach((t, i) => { if (!t.trim()) grades[i] = { points: 0, feedback: "לא נכתבה תשובה, ולכן אין מה לבדוק." }; });
      const score = e.questions.multiple.filter((q, i) => q.correct === answers.choices[i]).length * 10 + grades[0].points + grades[1].points;
      return { grades, score, status: "graded" };
    });
    return {};
  }],
].map(([method, path, run]) => ({ method, run, match: new RegExp(`^${path.replace(/:id/g, "([\\w-]+)")}$`) }));

async function api(method, path, body) {
  const url = new URL(path, "https://x");
  for (const r of ROUTES) {
    const m = r.method === method && r.match.exec(url.pathname);
    if (m) return r.run(m.slice(1), body, url.searchParams);
  }
  return fail(404, "הפעולה לא קיימת באפליקציה");
}

async function writeSession(row, context, on) {
  await put("sessions", row);
  on.start({ id: row.id });
  try {
    const content = await teacher.lesson(row.action, row.topic, row.level, context, on);
    await patch("sessions", row.id, { content, status: "done" });
    on.done({ ...row, content, status: "done" });
  } catch (e) {
    await remove([row.id]);
    on.error({ detail: problem(e) });
  }
}

const starting = new Set(); // stops a double tap from writing the same course lesson twice
async function stream(path, body, on) {
  if (!path.startsWith("/courses/")) needKey();
  const row = { id: newId(), content: "", status: "pending", messages: [], created_at: now() };
  let m;
  if ((m = /^\/(learn|share)\/stream$/.exec(path))) return busy(() => writeSession({ ...row, action: m[1], topic: body.topic, level: body.level }, "", on));
  if ((m = /^\/courses\/(\w+)\/lessons\/(\d+)\/stream$/.exec(path))) {
    const lock = `${m[1]}/${m[2]}`, n = Number(m[2]);
    if (starting.has(lock)) fail(409, "השיעור הזה כבר נכתב");
    starting.add(lock);
    try {
      const c = await courseView(m[1]);
      if (c.lessons[n - 1].status) fail(409, "השיעור הזה כבר נכתב");
      const ready = c.catalog_id && await readyLesson(c, n);
      if (ready) {
        const s = { ...row, action: "learn", topic: c.plan.lessons[n - 1].title, level: c.level, course_id: c.id, lesson_no: n, status: "done", content: ready.content,
          practice: { questions: ready.questions, cards: ready.cards } };
        await put("sessions", s);
        await put("cards", ...newCards(s));
        on.start({ id: s.id });
        on.done({ ...s, practice: quizView(s) });
        return;
      }
      needKey();
      return await busy(() => writeSession({ ...row, action: "learn", topic: c.plan.lessons[n - 1].title, level: c.level, course_id: c.id, lesson_no: n }, teacher.lessonContext(c.plan, n), on));
    } finally { starting.delete(lock); }
  }
  if ((m = /^\/sessions\/(\w+)\/ask\/stream$/.exec(path))) {
    const s = await finished(m[1]);
    return busy(async () => {
      on.start({});
      try {
        const answer = await teacher.answer(s, s.messages.slice(-10), body.question, on.text), fresh = await get("sessions", s.id);
        if (fresh) await patch("sessions", s.id, { messages: [...fresh.messages, { question: body.question, answer }] });
        on.done({});
      } catch (e) { on.error({ detail: problem(e) }); }
    });
  }
  return fail(404, "הפעולה לא קיימת באפליקציה");
}

// ---------- updates ----------

const updateState = () => JSON.parse(phone.updateState());
function updates({ h, action }) {
  const line = h("p", { class: "soft", role: "status" }), b = h("button", { class: "btn" });
  const draw = () => {
    const u = updateState();
    line.textContent = { current: `מותקנת גרסה 1.${u.installed}, העדכנית ביותר שנמצאה.`, checking: "בודק אם יש גרסה חדשה…", offline: `מותקנת גרסה 1.${u.installed}. לא הצלחנו לבדוק אם יש חדשה.`,
      ready: `גרסה 1.${u.version} ירדה ומוכנה להתקנה.` }[u.state];
    b.textContent = u.state === "ready" ? "התקנת העדכון" : "בדיקת עדכון";
    b.disabled = u.state === "checking";
  };
  b.onclick = action(b, null, async () => { if (updateState().state === "ready") phone.installUpdate(); else phone.checkUpdate(); setTimeout(draw); });
  addEventListener("galn-update", draw);
  draw();
  return h("section", { class: "part" }, h("h2", {}, "עדכונים"),
    h("p", { class: "soft" }, "האפליקציה בודקת לבד אם יש גרסה חדשה ותכנים חדשים. " + (phone.web ? "גרסה חדשה נכנסת לשימוש בפתיחה הבאה." : "בפעם הראשונה אנדרואיד יבקש אישור שלכם, ומאנדרואיד 12 העדכונים הבאים מותקנים לבד כשיוצאים מהאפליקציה.")), line, b);
}

// ---------- installing on a computer or an iPhone ----------

function installing({ h }) {
  const apple = /iPhone|iPad/.test(navigator.userAgent) || (/Mac/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
  const how = phone.standalone() ? h("p", { class: "soft" }, "GALN מותקנת במכשיר הזה.")
    : phone.canInstall() ? h("button", { class: "btn main", onclick: () => phone.install() }, "התקנת GALN")
      : h("p", { class: "soft" }, apple ? "ב-Safari לוחצים על כפתור השיתוף, ואז על ״הוספה למסך הבית״." : "ב-Edge או ב-Chrome פותחים את תפריט הדפדפן (שלוש הנקודות) ובוחרים להתקין את האתר כאפליקציה.");
  return h("section", { class: "part" }, h("h2", {}, "התקנה"), how);
}

// ---------- settings page ----------

function settingsPage({ h, show, field, choices, action, errorLine, toast, confirmBox }) {
  const p = prefs(), err = errorLine(), save = h("button", { class: "btn main" }, key ? "בדיקה ושמירה" : "חיבור המורה");
  const form = h("form", { class: "sheet" },
    field(key ? "מפתח חדש (ריק כדי להשאיר את הקיים)" : "מפתח API", { name: "key", type: "password", dir: "ltr", autocomplete: "off", autocapitalize: "off", spellcheck: "false", placeholder: "sk-ant-…", required: !key }),
    h("fieldset", {}, h("legend", {}, "המורה"), choices("model", [["claude-opus-5-6", "הרמה הגבוהה ביותר"], ["claude-sonnet-5-6", "חסכוני, כחצי מחיר"]], p.model || "claude-opus-5-6")),
    h("fieldset", {}, h("legend", {}, "חיפוש מקורות ברשת לפני כל שיעור"), choices("research", [["on", "כן"], ["off", "לא, זול יותר"]], p.research === false ? "off" : "on")),
    h("div", { class: "go" }, save), err);
  form.addEventListener("submit", action(save, err, async () => {
    const f = new FormData(form), typed = f.get("key").trim(), first = !key;
    try { await teacher.checkKey(typed || key, f.get("model")); } catch (e) { err.textContent = problem(e); return; }
    if (typed && !phone.setKey(typed)) { err.textContent = "המכשיר לא הצליח לשמור את המפתח. נסו שוב."; return; }
    localStorage.setItem("settings", JSON.stringify({ model: f.get("model"), research: f.get("research") === "on" }));
    loadSettings();
    toast("המורה מחובר");
    if (first) { location.hash = "#/"; return; }
    draw();
  }));
  const forget = h("button", { class: "link danger" }, "מחיקת המפתח מהמכשיר");
  forget.onclick = action(forget, null, async () => {
    if (!(await confirmBox("למחוק את המפתח?", "השיעורים יישארו. כדי ללמוד נושא חדש יהיה צריך להזין מפתח שוב.", "מחיקת המפתח"))) return;
    phone.setKey(""); loadSettings(); draw(); toast("המפתח נמחק");
  });
  const backup = h("button", { class: "btn" }, "שמירת גיבוי");
  backup.onclick = action(backup, null, async () => {
    const data = { galn: 1, saved_at: now() };
    for (const t of TABLES) data[t] = await all(t);
    phone.saveFile(`GALN-backup-${new Date().toISOString().slice(0, 10)}.json`, JSON.stringify(data));
  });
  const restore = h("button", { class: "btn" }, "שחזור מגיבוי");
  restore.onclick = () => phone.openFile();
  window.galnFile = action(restore, null, async () => {
    let data;
    try { data = JSON.parse(phone.takeFile()); } catch { data = null; }
    if (data?.galn !== 1 || !TABLES.every((t) => Array.isArray(data[t]) && data[t].every((r) => typeof r?.id === "string"))) { toast("הקובץ הזה הוא לא גיבוי של GALN"); return; }
    if (!(await confirmBox("לשחזר את הגיבוי?", `${data.sessions.length} שיעורים ו-${data.courses.length} קורסים יתווספו למה שיש במכשיר.`, "שחזור"))) return;
    await tx("readwrite", (s) => TABLES.forEach((t) => data[t].filter((r) => r.status !== "pending" && r.status !== "grading").forEach((r) => s(t).put(r))));
    toast("הגיבוי שוחזר");
  });
  const draw = () => settingsPage({ h, show, field, choices, action, errorLine, toast, confirmBox });
  show("הגדרות", h("div", { class: "narrow" }, h("h1", {}, key ? "הגדרות" : "חיבור המורה"),
    !key && h("div", {}, h("p", {}, "לא חובה. ", h("a", { href: "#/catalog" }, "השיעורים המוכנים בקטלוג"), " פתוחים גם בלי מפתח, עם המבחנים והכרטיסיות שלהם."),
      h("p", {}, "מורה מחובר כותב שיעורים וקורסים על כל נושא, עונה על שאלות ובודק מבחנים. הוא עובד עם חשבון ה-AI שלך, ואת המפתח מזינים פעם אחת."),
      h("ol", { class: "steps" }, h("li", {}, "נכנסים ל-", h("a", { href: "https://platform.claude.com/settings/keys" }, "Claude Console"), " ופותחים חשבון."), h("li", {}, "טוענים יתרה קטנה ומגדירים תקרת הוצאה חודשית."), h("li", {}, "יוצרים מפתח (Create Key), מעתיקים ומדביקים כאן."))),
    form,
    h("p", { class: "soft small go" }, "המפתח נשמר מוצפן במכשיר ונשלח רק ל-Anthropic. כל שיעור מחויב בחשבון שלך שם. מנוי של Claude לא כולל שימוש כזה."), key && forget, phone.web && installing({ h }), updates({ h, action }),
    h("section", { class: "part" }, h("h2", {}, "גיבוי"), h("p", { class: "soft" }, "השיעורים שמורים רק במכשיר הזה, ונמחקים אם מסירים את האפליקציה" + (phone.web ? " או מוחקים את נתוני הדפדפן" : "") + ". הגיבוי לא כולל את המפתח."), h("div", { class: "row" }, backup, restore))));
}

// ---------- start ----------

/** Chat apps show Markdown links badly, so [1](address) becomes [1], and a source becomes "title: address". */
const plainText = (md) => md.replace(/\[&#91;(\d+)&#93;\]\([^)]*\)/g, "[$1]").replace(/\[([^\]]+)\]\((https?:[^)]*)\)/g, "$1: $2")
  .replace(/&#(\d+);/g, (_, n) => String.fromCharCode(n));

const chrome = Number(/Chrome\/(\d+)/.exec(navigator.userAgent)?.[1] || 999);
await recover();
loadSettings();
if (!key && !location.hash) history.replaceState(null, "", "#/catalog"); // ready lessons need no key
refreshCatalog();
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshCatalog(); });
window.galnLocal = {
  update: () => (updateState().state === "ready" ? updateState().version : null),
  installUpdate: () => phone.installUpdate(),
  api, stream, settings: settingsPage,
  outdated: !phone.web && chrome < 111,
  canInstall: () => !!phone.canInstall?.(),
  install: () => phone.install(),
  share: (s) => phone.share(s.topic, `${s.topic}\n\n${plainText(s.content)}\n\nנכתב על ידי מורה AI באפליקציית GALN`),
  print: (title) => phone.print(title),
};
