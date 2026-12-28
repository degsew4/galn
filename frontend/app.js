import { marked } from "./vendor/marked.js";
import DOMPurify from "./vendor/purify.js";

// ---------- small helpers ----------

const $ = (id) => document.getElementById(id);
const main = $("main");
const local = window.galnLocal; // set only inside the Android app, which answers requests on the phone itself
const LEVELS = { beginner: "מתחילים", intermediate: "בינוני", advanced: "מתקדמים", university: "אוניברסיטאי" };
const ACTIONS = { learn: "שיעור", course: "קורס מלא", share: "סיכום לשיתוף", price: "תוכנית תמחור למורים" };
const KINDS = { learn: "שיעור", share: "סיכום לשיתוף", price: "תוכנית תמחור", ask: "שאלה למורה", refund: "החזר",
  purchase: "רכישה", bonus: "מתנה", admin: "עדכון מנהל" };

let me = null;
let pricing = { payments: false, prices: {} };
/** On a device with no teacher connected, everything that needs one is simply not shown. */
const readOnly = () => local && !pricing.teacher_ready;
let afterLogin = ""; // where to continue after signing in
let draft = null; // a topic typed before signing in
let view = 0; // changes on every navigation, so late answers do not draw over a newer page

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k in el && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(9).filter((x) => x != null && x !== false));
  return el;
}

const nf = new Intl.NumberFormat("he-IL", { maximumFractionDigits: 2 });
const money = (n) => new Intl.NumberFormat("he-IL", { style: "currency", currency: "ILS", minimumFractionDigits: 0, maximumFractionDigits: 2 }).format(n);
const credits = (n) => (n === 1 ? "קרדיט אחד" : `${nf.format(n)} קרדיטים`);
const date = (t) => new Date(t * 1000).toLocaleDateString("he-IL", { day: "numeric", month: "long", year: "numeric" });
const shortDate = (t) => new Date(t * 1000).toLocaleDateString("he-IL");
const go = (path) => { location.hash = `#/${path}`; };

DOMPurify.addHook("afterSanitizeAttributes", (n) => {
  if (n.tagName === "A") { n.target = "_blank"; n.rel = "noopener noreferrer nofollow"; }
});
// Formulas are lifted out before Markdown runs, so * and _ inside them stay untouched.
const MATH = /(```[\s\S]*?(?:```|$)|`[^`\n]*`)|\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)/g;
const SLOT = /\uE000(\d+)\uE001/;
// Browsers ignore MathML's old "mathvariant" styles, so \mathbb{R} would look like a plain R. Use the real letters: ℝ, 𝒜, 𝔤.
const LETTERS = { // the code of A, of a, of 0, and the letters that Unicode keeps elsewhere
  "double-struck": [0x1d538, 0x1d552, 0x1d7d8, { C: "ℂ", H: "ℍ", N: "ℕ", P: "ℙ", Q: "ℚ", R: "ℝ", Z: "ℤ" }],
  script: [0x1d49c, 0x1d4b6, 0, { B: "ℬ", E: "ℰ", F: "ℱ", H: "ℋ", I: "ℐ", L: "ℒ", M: "ℳ", R: "ℛ", e: "ℯ", g: "ℊ", o: "ℴ" }],
  fraktur: [0x1d504, 0x1d51e, 0, { C: "ℭ", H: "ℌ", I: "ℑ", R: "ℜ", Z: "ℨ" }],
  bold: [0x1d400, 0x1d41a, 0x1d7ce, {}],
  "bold-italic": [0x1d468, 0x1d482, 0, {}],
};
function styleLetters(root) {
  for (const n of root.querySelectorAll("[mathvariant]")) {
    const set = LETTERS[n.getAttribute("mathvariant")];
    if (!set || n.children.length) continue;
    const [upper, lower, digit, other] = set;
    n.textContent = [...n.textContent].map((c) => other[c] || (/[A-Z]/.test(c) ? String.fromCodePoint(upper + c.charCodeAt(0) - 65)
      : /[a-z]/.test(c) ? String.fromCodePoint(lower + c.charCodeAt(0) - 97) : /\d/.test(c) && digit ? String.fromCodePoint(digit + Number(c)) : c)).join("");
    n.setAttribute("mathvariant", "normal");
  }
}
function formula(tex, block) {
  const el = h(block ? "div" : "span", { class: block ? "formula" : "formula-in", dir: "ltr" });
  try { window.katex.render(tex, el, { displayMode: block, output: "mathml", throwOnError: true }); styleLetters(el); } catch { el.textContent = tex; }
  return el;
}
function liftMath(text) {
  const found = [];
  const out = text.replace(/[\uE000\uE001]/g, "").replace(MATH, (all, code, d1, d2, inline) => {
    if (code != null) return code;
    const block = inline == null;
    found.push([(d1 ?? d2 ?? inline).trim(), block]);
    return `\uE000${found.length - 1}\uE001`;
  });
  return { out, found };
}
function dropMath(root, found) {
  if (!found.length) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), nodes = [];
  while (walker.nextNode()) if (SLOT.test(walker.currentNode.data)) nodes.push(walker.currentNode);
  for (const n of nodes) {
    n.replaceWith(...n.data.split(/(\uE000\d+\uE001)/).map((p) => { const m = SLOT.exec(p); return m && found[m[1]] ? formula(...found[m[1]]) : p; }));
  }
}
function renderMarkdown(el, text) {
  const { out, found } = liftMath(text);
  el.innerHTML = DOMPurify.sanitize(marked.parse(out), {
    FORBID_TAGS: ["img", "style", "form", "input", "button", "video", "audio", "iframe", "svg", "math"], FORBID_ATTR: ["style", "class", "id"],
  });
  dropMath(el, found);
}
/** Plain text that may hold formulas. */
function rich(text) {
  const { out, found } = liftMath(text), el = h("span", {}, out);
  dropMath(el, found);
  return el;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").classList.add("on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.remove("on"), 5000);
}

class ApiError extends Error {
  constructor(status, detail) { super(detail); this.status = status; }
}

async function send(method, path, body) {
  let r;
  try {
    r = await fetch(`/api${path}`, {
      method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined,
    });
  } catch { throw new ApiError(0, "אין חיבור לשרת. בדקו את האינטרנט ונסו שוב."); }
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    if (r.status === 401 && me) { me = null; drawTop(); go("login"); }
    throw new ApiError(r.status, typeof data.detail === "string" ? data.detail : "משהו השתבש בשרת. נסו שוב בעוד רגע.");
  }
  return r;
}
const fromPhone = (e) => (e?.detail ? new ApiError(e.status, e.detail) : e);
async function api(method, path, body) {
  if (!local) return (await send(method, path, body)).json();
  try { return await local.api(method, path, body); } catch (e) { throw fromPhone(e); }
}

async function stream(path, body, on) {
  if (local) { try { await local.stream(path, body, on); } catch (e) { throw fromPhone(e); } return; }
  const reader = (await send("POST", path, body)).body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "", ended = false;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let cut;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const event = /^event: (.*)$/m.exec(block)?.[1];
        if (!event) continue;
        if (event === "done" || event === "error") ended = true;
        on[event]?.(JSON.parse(/^data: (.*)$/m.exec(block)[1]));
      }
    }
  } catch (e) { if (ended) throw e; }
  if (!ended) on.lost();
}

/** Draws growing text at most once per frame. */
function liveText(el) {
  let text = "", queued = false;
  const draw = () => { queued = false; renderMarkdown(el, text.replace(/\[\^(\d+)\]/g, "[$1]")); };
  el.classList.add("writing");
  return {
    add(t) { text += t; if (!queued) { queued = true; requestAnimationFrame(draw); } },
    end() { draw(); el.classList.remove("writing"); },
  };
}

/** Disables a button while its work runs, and shows any problem next to it. */
function action(button, errorEl, work) {
  return async (e) => {
    e?.preventDefault();
    if (button.disabled) return;
    button.disabled = true;
    if (errorEl) errorEl.textContent = "";
    try { await work(); } catch (err) {
      if (!(err instanceof ApiError)) console.error(err);
      const text = err instanceof ApiError ? err.message : "משהו השתבש. רעננו את הדף ונסו שוב.";
      if (errorEl) errorEl.textContent = text; else toast(text);
    } finally { button.disabled = false; }
  };
}

const errorLine = () => h("p", { class: "error", role: "alert" });
function field(label, props) {
  const id = `f-${props.name}`;
  return h("div", { class: "field" }, h("label", { for: id }, label), h("input", { id, required: true, ...props }));
}
function choices(name, options, value, onchange) {
  return h("div", { class: "choices" }, options.map(([v, label]) =>
    h("label", { class: "choice" }, h("input", { type: "radio", name, value: v, checked: v === value, onchange }), h("span", {}, label))));
}
function show(title, ...kids) {
  document.title = title ? `${title} - GALN` : "GALN - ללמוד כל נושא";
  main.replaceChildren(...kids.flat().filter(Boolean));
}
function confirmBox(title, text, yes) {
  return new Promise((resolve) => {
    const d = h("dialog", { "aria-label": title },
      h("h2", {}, title), h("p", {}, text),
      h("form", { method: "dialog", class: "row" }, h("button", { class: "btn main", value: "yes" }, yes), h("button", { class: "btn", value: "" }, "ביטול")));
    d.addEventListener("close", () => { resolve(d.returnValue === "yes"); d.remove(); });
    document.body.append(d);
    d.showModal();
  });
}

async function refreshMe() {
  try { me = await api("GET", "/auth/me"); } catch (e) { if (e.status === 401) me = null; else if (me === null) throw e; }
  drawTop();
}

function drawTop() {
  const here = location.hash.split("/")[1] || "";
  const link = (path, text) => h("a", { href: `#/${path}`, "aria-current": here === path ? "page" : null }, text);
  $("top").replaceChildren(...[h("div", { class: "bar" },
    h("a", { class: "logo", href: "#/", "aria-label": "GALN, לדף הבית" }, "GALN"),
    me ? h("nav", { "aria-label": "ראשי" }, !readOnly() && link("", "שיעור חדש"), link("catalog", "קטלוג"), link("library", "הלימודים שלי"), link("cards", "חזרה"),
      local ? link("settings", "הגדרות") : link("account", "חשבון"), me.role === "admin" && link("admin", "ניהול")) : h("nav", { "aria-label": "ראשי" }, link("catalog", "קטלוג"), link("login", "כניסה"), link("register", "הרשמה")),
    me && pricing.payments && h("a", { class: "balance num", href: "#/credits" }, credits(me.balance))),
  local?.canInstall() && h("div", { class: "news" }, h("span", {}, "אפשר להתקין את GALN במכשיר הזה."), h("button", { class: "link", onclick: () => local.install() }, "התקנה")),
  local?.update() && h("div", { class: "news" }, h("span", {}, `גרסה 1.${local.update()} מוכנה.`), h("button", { class: "link", onclick: () => local.installUpdate() }, "עדכון עכשיו"))].filter(Boolean));
}
addEventListener("galn-update", () => drawTop());

// ---------- new lesson ----------

async function home(v) {
  if (readOnly()) { history.replaceState(null, "", "#/catalog"); await route(); return; }
  if (local) pricing = await api("GET", "/pricing");
  const stats = me ? await api("GET", "/stats") : null;
  if (v !== view) return;
  const topic = h("input", { class: "topic", id: "topic", name: "topic", maxlength: "300", required: true, autocomplete: "off",
    placeholder: "למשל: למה השמיים כחולים", value: draft?.topic || "" });
  const err = errorLine();
  const button = h("button", { class: "btn main", type: "submit" });
  const picked = (n) => form.elements[n].value;
  const label = () => { button.textContent = `${{ learn: "התחלת השיעור", course: "בניית הקורס", share: "כתיבת סיכום", price: "בניית תוכנית" }[picked("action")]}${pricing.payments && pricing.prices[picked("action")] ? `, ${credits(pricing.prices[picked("action")])}` : ""}`; };
  const form = h("form", {},
    h("label", { for: "topic" }, "מה לומדים היום?"), topic,
    h("fieldset", {}, h("legend", {}, "רמה"), choices("level", Object.entries(LEVELS), draft?.level || "beginner")),
    h("fieldset", {}, h("legend", {}, "מה להכין"), choices("action", Object.entries(ACTIONS).filter(([k]) => k !== "price" || pricing.payments), draft?.action || "learn", () => label())),
    h("div", { class: "go" }, button), err);
  label();
  form.addEventListener("submit", action(button, err, async () => {
    const want = { topic: topic.value.trim(), level: picked("level"), action: picked("action") };
    if (!want.topic) { topic.focus(); return; }
    if (!me) { draft = want; go("register"); return; }
    if (want.action === "course") {
      const c = await api("POST", "/courses", { topic: want.topic, level: want.level });
      draft = null;
      go(`course/${c.id}`);
      return;
    }
    try { await startLesson(want); } catch (e) {
      if (e.status === 409) { pricing = await api("GET", "/pricing"); label(); }
      throw e;
    }
  }));
  const sheet = h("div", {}, h("div", { class: "sheet page" }, form), h("p", { class: "go" }, "לא יודעים במה להתחיל? ", h("a", { href: "#/catalog" }, "לקטלוג הקורסים")));
  if (me) {
    show("", !pricing.teacher_ready && notReady(), local?.outdated && h("p", { class: "warn" }, "כדי שהנוסחאות והעיצוב יוצגו נכון, עדכנו את ״Android System WebView״ בחנות Google Play."),
      h("h1", {}, me.name ? `שלום, ${me.name}` : "שיעור חדש"), h("p", { class: "soft" }, "שיעור אחד על שאלה ממוקדת, או קורס שלם עם סילבוס ומבחן."), sheet,
      h("dl", { class: "glance num" }, [["שיעורים", stats.lessons], ["ימי לימוד ברצף", stats.streak],
        ["ממוצע במבחנים", stats.quiz_average == null ? "אין עדיין" : `${stats.quiz_average}%`], ["כרטיסיות לחזרה", stats.cards_due]]
        .map(([k, n]) => h("div", {}, h("dt", {}, k), h("dd", {}, String(n))))));
  } else {
    show("", h("div", { class: "start" }, h("h1", {}, "ללמוד כל נושא, עד רמה אוניברסיטאית"),
      h("p", { class: "lead" }, `כותבים נושא ומקבלים שיעור או קורס מלא, עם מקורות שאפשר לבדוק.${pricing.payments ? ` ${credits(pricing.signup_bonus)} במתנה בהרשמה.` : ""}`), sheet), sample());
  }
}

const notReady = () => h("p", { class: "warn", role: "status" }, local ? ["המורה עוד לא מחובר. ", h("a", { href: "#/settings" }, "לחיבור המורה")] : me?.role === "admin"
  ? "המורה עוד לא מחובר. הוסיפו ANTHROPIC_API_KEY לקובץ ‎.env והפעילו את השרת מחדש." : "המורה עוד לא מחובר, ולכן אי אפשר להתחיל שיעור כרגע.");

function sample() {
  const options = ["כי הים משתקף בהם", "כי האוויר מפזר אור כחול יותר מאור אדום", "כי החלל כחול"];
  const reply = h("p", { class: "why", role: "status" });
  const mark = h("span", { class: "pen mark", "aria-hidden": "true" });
  const pick = (e) => {
    const ok = e.target.value === "1";
    mark.textContent = ok ? "✓" : "✗";
    reply.textContent = ok ? "נכון. גלים קצרים, כמו כחול, מתפזרים באוויר הרבה יותר מגלים ארוכים." : "לא מדויק. כדאי לחשוב מה קורה לאור כשהוא עובר באוויר, ולנסות שוב.";
  };
  return h("div", { class: "sample" },
    h("div", { class: "sheet page" }, h("h2", {}, "רגע, בודקים שהבנו"),
      h("fieldset", { class: "q" }, mark, h("legend", {}, "למה השמיים כחולים ביום?"), choices("sample", options.map((o, i) => [String(i), o]), null, pick), reply)),
    h("ul", { class: "facts" },
      [["מקורות אמיתיים", "לפני כל שיעור המורה מחפש ברשת, ומצרף קישורים למה שהסתמך עליו."], ["קורס שלם", "סילבוס, שיעורים שנבנים זה על זה ומבחן מסכם."],
        ["שאלות תוך כדי", "המורה מכיר את השיעור ועונה על מה שלא היה ברור."], ["בדיקה עם הסברים", "גם תשובות פתוחות נבדקות, עם פירוט מה חסר."], ["חזרה מתוזמנת", "כרטיסיות שחוזרות במרווחים שגדלים ככל שזוכרים."]]
        .map(([a, b]) => h("li", {}, h("b", {}, a), h("span", { class: "soft" }, b)))));
}

const startLesson = (want) => writeLesson(want, `/${want.action}/stream`,
  { topic: want.topic, level: want.level, max_price: pricing.payments ? pricing.prices[want.action] : null }, () => { draft = want; go(""); route(); }, "library");
const startCourseLesson = (c, n) => writeLesson({ topic: c.lessons[n - 1].title, level: c.level, action: "learn", course_id: c.id, lesson_no: n },
  `/courses/${c.id}/lessons/${n}/stream`, null, () => route(), `course/${c.id}`);

async function writeLesson(want, path, payload, back, home) {
  const body = h("div", { class: "prose", dir: "auto" }), status = h("p", { class: "soft writing", role: "status" }, "המורה מתחיל…");
  let live, mine;
  await stream(path, payload, {
    start() {
      draft = null; mine = ++view;
      show(want.topic, h("article", { class: "sheet page", "aria-busy": "true" }, lessonHead(want), status, body));
      scrollTo(0, 0);
      if (pricing.payments) refreshMe();
    },
    status(t) { status.textContent = t; },
    text(t) { if (!live) { status.remove(); live = liveText(body); } live.add(t); },
    done(s) {
      live?.end();
      if (mine === view) { history.replaceState(null, "", `#/lesson/${s.id}`); drawTop(); if (s.practice) route(); else drawLesson({ ...s, messages: [], practice: null }); } else toast("השיעור מוכן ומחכה ב״הלימודים שלי״");
    },
    error(e) { if (pricing.payments) refreshMe(); if (mine === view) back(); toast(e.detail); },
    lost() { if (mine === view) { if (location.hash === `#/${home}`) route(); else go(home); } toast("החיבור נותק, אבל המורה ממשיך לכתוב. השיעור יופיע ב״הלימודים שלי״."); },
  });
}

// ---------- a lesson ----------

const lessonHead = (s) => h("header", { class: "lesson-head" }, s.course_id && h("p", { class: "no-print" }, h("a", { href: `#/course/${s.course_id}` }, "חזרה לקורס")), h("h1", { dir: "auto" }, s.topic),
  h("p", { class: "soft" }, `${s.lesson_no ? `שיעור ${s.lesson_no} בקורס` : ACTIONS[s.action]}, רמה: ${LEVELS[s.level]}`));

async function lesson(v, id) {
  const s = await api("GET", `/sessions/${encodeURIComponent(id)}`);
  if (v !== view) return;
  if (s.status === "pending") {
    show(s.topic, h("article", { class: "sheet page" }, lessonHead(s), h("p", { class: "writing" }, "המורה עוד כותב את השיעור הזה ")));
    setTimeout(() => v === view && lesson(v, id).catch(fail), 2000);
    return;
  }
  drawLesson(s);
}

function drawLesson(s) {
  const body = h("div", { class: "prose", dir: "auto" });
  renderMarkdown(body, s.content.replace(/^\s*# .+\n/, "")); // the title is already above
  show(s.topic, h("article", { class: "sheet page" }, lessonHead(s), body, tools(s), questions(s), s.action === "learn" && practice(s),
    s.course_id && h("div", { class: "part no-print" }, h("a", { class: "btn main", href: `#/course/${s.course_id}` }, "המשך בקורס"))));
}

function tools(s) {
  const share = h("button", { class: "btn" }), stop = h("button", { class: "link" }, "הפסקת השיתוף");
  const draw = () => { share.textContent = s.share_id ? "העתקת קישור" : "שיתוף בקישור"; stop.hidden = !s.share_id; };
  share.onclick = action(share, null, async () => {
    if (!s.share_id) s.share_id = (await api("POST", `/sessions/${s.id}/share-link`)).share_id;
    draw();
    const url = `${location.origin}/#/s/${s.share_id}`;
    try { await navigator.clipboard.writeText(url); toast("הקישור הועתק. כל מי שמחזיק בו יכול לקרוא את השיעור."); } catch { prompt("הקישור לשיתוף:", url); }
  });
  stop.onclick = action(stop, null, async () => { await api("DELETE", `/sessions/${s.id}/share-link`); s.share_id = null; draw(); toast("השיתוף הופסק. הקישור כבר לא עובד."); });
  if (local) { share.textContent = "שיתוף"; stop.hidden = true; share.onclick = action(share, null, async () => { if ((await local.share(s)) === "copied") toast("השיעור הועתק. אפשר להדביק אותו בכל מקום."); }); }
  const del = h("button", { class: "link danger" }, "מחיקה");
  del.onclick = action(del, null, async () => {
    if (!(await confirmBox("למחוק את השיעור?", "יימחקו גם השאלות, תוצאות המבחן והכרטיסיות שלו. אי אפשר לשחזר.", "מחיקת השיעור"))) return;
    await api("DELETE", `/sessions/${s.id}`);
    toast("השיעור נמחק");
    go(s.course_id ? `course/${s.course_id}` : "library");
  });
  if (!local) draw();
  return h("div", { class: "row no-print part" }, share, h("button", { class: "btn", onclick: () => (local ? local.print(s.topic) : print()) }, local ? "שמירה כ-PDF" : "הדפסה"), stop, del);
}

function questions(s) {
  if (readOnly()) return null;
  const log = h("div", {});
  const add = (q, a) => {
    const el = h("div", { class: "prose", dir: "auto" });
    if (a != null) renderMarkdown(el, a);
    const box = h("div", {}, h("p", { class: "asked", dir: "auto" }, q), el);
    log.append(box);
    return { el, box };
  };
  s.messages.forEach((m) => add(m.question, m.answer));
  const input = h("textarea", { id: "ask", rows: 2, maxlength: "2000", required: true, dir: "auto" });
  const button = h("button", { class: "btn main" }, pricing.payments ? `שאלה למורה, ${credits(pricing.prices.ask)}` : "שאלה למורה");
  const err = errorLine();
  const form = h("form", { class: "no-print" }, h("div", { class: "ask" }, h("div", { class: "grow" }, h("label", { for: "ask" }, "מה לא היה ברור?"), input), button), err);
  form.addEventListener("submit", action(button, err, async () => {
    const q = input.value.trim();
    if (!q) return;
    let live, entry;
    await stream(`/sessions/${s.id}/ask/stream`, { question: q }, {
      start() { input.value = ""; entry = add(q); live = liveText(entry.el); if (pricing.payments) refreshMe(); },
      text: (t) => live.add(t),
      done: () => live.end(),
      error(e) { entry.box.remove(); input.value = q; err.textContent = e.detail; if (pricing.payments) refreshMe(); },
      lost() { live.end(); err.textContent = "החיבור נותק. התשובה תופיע כאן אחרי רענון הדף."; },
    });
  }));
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) form.requestSubmit(); });
  return h("section", { class: "part" }, h("h2", {}, "שאלות למורה"), log, form);
}

function practice(s) {
  const box = h("div", {});
  const intro = () => {
    const b = h("button", { class: "btn main" }, "הכנת מבחן וכרטיסיות"), err = errorLine();
    b.onclick = action(b, err, async () => {
      b.textContent = "המורה מכין שאלות…";
      try { s.practice = await api("POST", `/sessions/${s.id}/practice`); quiz(); } finally { b.textContent = "הכנת מבחן וכרטיסיות"; }
    });
    box.replaceChildren(h("p", { class: "soft" }, "חמש שאלות על השיעור, וכרטיסיות לחזרה בימים הבאים."), b, err);
  };
  const quiz = () => {
    const err = errorLine(), submit = h("button", { class: "btn main go" }, "בדיקת המבחן");
    const sets = s.practice.questions.map((q, i) => h("fieldset", { class: "q" }, h("legend", { dir: "auto" }, `${i + 1}. `, rich(q.prompt)),
      choices(`q${i}`, q.options.map((o, j) => [String(j), rich(o)]))));
    const form = h("form", {}, sets, submit, err);
    form.addEventListener("submit", action(submit, err, async () => {
      const answers = sets.map((_, i) => (form.elements[`q${i}`].value === "" ? -1 : Number(form.elements[`q${i}`].value)));
      const missing = answers.indexOf(-1);
      if (missing >= 0) { err.textContent = `עוד לא ענית על שאלה ${missing + 1}`; return; }
      const r = await api("POST", `/sessions/${s.id}/quiz`, { answers });
      r.results.forEach((x, i) => {
        sets[i].prepend(h("span", { class: "pen mark", role: "img", "aria-label": x.right ? "נכון" : "לא נכון" }, x.right ? "✓" : "✗"));
        sets[i].querySelectorAll(".choice")[x.correct].classList.add("right");
        sets[i].append(h("p", { class: "why", dir: "auto" }, rich(x.explanation)));
        sets[i].querySelectorAll("input").forEach((n) => { n.disabled = true; });
      });
      const again = h("button", { class: "btn", type: "button", onclick: quiz }, "מבחן מחדש");
      const words = r.score === r.total ? "מצוין!" : r.score >= 3 ? "טוב מאוד" : "כדאי לחזור על השיעור";
      submit.replaceWith(h("div", { role: "status" }, h("p", { class: "pen grade" }, `${r.score} מתוך ${r.total}. ${words}`)), h("div", { class: "row" }, again, h("a", { class: "btn", href: "#/cards" }, "לכרטיסיות")));
    }));
    box.replaceChildren(form);
  };
  if (s.practice) quiz(); else intro();
  return h("section", { class: "part no-print" }, h("h2", {}, "בודקים שהבנו"), box);
}

async function sharedLesson(v, id) {
  const s = await api("GET", `/shared/${encodeURIComponent(id)}`);
  if (v !== view) return;
  const body = h("div", { class: "prose", dir: "auto" });
  renderMarkdown(body, s.content.replace(/^\s*# .+\n/, "")); // the title is already above
  show(s.topic, h("article", { class: "sheet page" }, lessonHead(s), body,
    h("div", { class: "part no-print" }, h("p", { class: "soft" }, "השיעור נכתב על ידי מורה AI. כדאי לבדוק עובדות חשובות במקור נוסף."), !me && h("a", { class: "btn main", href: "#/register" }, "ללמוד נושא משלי"))));
}

// ---------- library and flashcards ----------

async function library(v) {
  const list = h("ul", { class: "list" });
  let run = 0;
  const load = async (q) => {
    const mine = ++run, rows = await api("GET", `/sessions?q=${encodeURIComponent(q)}`);
    if (mine !== run) return;
    list.replaceChildren(...rows.map((s) => h("li", {}, h("a", { class: "item", href: `#/lesson/${s.id}` },
      h("span", {}, h("span", { class: "title", dir: "auto" }, s.topic), h("br"), h("span", { class: "soft small" }, `${ACTIONS[s.action]}, ${date(s.created_at)}`)),
      h("span", { class: "soft num" }, s.status === "pending" ? "בכתיבה" : s.best_score != null ? `${s.best_score}% במבחן` : "")))));
    if (!rows.length) list.replaceChildren(h("li", { class: "empty" }, q ? `אין שיעורים עם ״${q}״.` : ["עוד אין כאן שיעורים. ", h("a", { href: "#/" }, "להתחלת שיעור")]));
  };
  const [courses] = await Promise.all([api("GET", "/courses"), load("")]);
  if (v !== view) return;
  let timer;
  show("הלימודים שלי", h("h1", {}, "הלימודים שלי"),
    courses.length > 0 && h("section", { class: "go" }, h("h2", {}, "קורסים"), h("div", { class: "sheet flush" }, h("ul", { class: "list" }, courses.map((c) => h("li", {}, h("a", { class: "item", href: `#/course/${c.id}` },
      h("span", {}, h("span", { class: "title", dir: "auto" }, c.title), h("br"), h("span", { class: "soft small" }, `רמה: ${LEVELS[c.level]}`)),
      h("span", { class: "soft num" }, c.status === "pending" ? "בבנייה" : c.best_exam != null ? `ציון ${c.best_exam}` : `${c.done} מתוך ${c.lessons} שיעורים`))))))),
    courses.length > 0 && h("h2", { class: "gap" }, "שיעורים בודדים"),
    h("div", { class: "field go" }, h("label", { for: "find" }, "חיפוש לפי נושא"), h("input", { id: "find", type: "search", oninput: (e) => { clearTimeout(timer); timer = setTimeout(() => load(e.target.value.trim()).catch(fail), 250); } })),
    h("div", { class: "sheet flush" }, list));
}

// ---------- the shared catalog ----------

const seen = { field: "", level: "", q: "" }; // the filters stay when coming back to the list
async function catalog(v, id) {
  if (id) { await catalogCourse(v, id); return; }
  const c = await api("GET", "/catalog");
  if (v !== view) return;
  const names = Object.fromEntries(c.fields.map((f) => [f.id, f.name])), list = h("div", {}), count = h("p", { class: "soft num go", role: "status" });
  const draw = () => {
    const words = seen.q.toLowerCase().split(/\s+/).filter(Boolean);
    const found = c.courses.filter((x) => (!seen.field || x.field === seen.field) && (!seen.level || x.level === seen.level)
      && words.every((w) => `${x.title} ${x.description} ${names[x.field]}`.toLowerCase().includes(w)));
    count.textContent = found.length === 1 ? "קורס אחד" : `${found.length} קורסים`;
    const item = (x) => h("li", {}, h("a", { class: "item", href: `#/catalog/${x.id}` },
      h("span", {}, h("span", { class: "title" }, x.title), h("br"), h("span", { class: "soft small" }, x.description)),
      h("span", { class: "soft num side" }, LEVELS[x.level], h("br"), `${x.lessons} שיעורים`, x.ready > 0 && [h("br"), h("b", { class: "plus" }, x.ready === 1 ? "אחד מוכן" : `${x.ready} מוכנים`)])));
    const ready = found.filter((x) => x.ready), all = !seen.field && !seen.level && !words.length;
    list.replaceChildren(...(all && ready.length ? [h("section", {}, h("h2", {}, "אפשר להתחיל מיד"), h("div", { class: "sheet flush go" }, h("ul", { class: "list" }, ready.map(item))))] : []), ...(found.length ? c.fields.map((f) => [f, found.filter((x) => x.field === f.id)]).filter(([, xs]) => xs.length).map(([f, xs]) => h("section", {}, h("h2", {}, f.name),
      h("div", { class: "sheet flush go" }, h("ul", { class: "list" }, xs.map(item)))))
      : [h("div", { class: "sheet" }, readOnly() ? "אין קורס כזה בקטלוג. נסו מילה אחרת או תחום אחר." : ["אין קורס כזה בקטלוג, אבל אפשר ללמוד כל נושא. ", h("a", { href: "#/", onclick: () => { draft = { topic: seen.q, level: seen.level || "beginner", action: "course" }; } }, "לבנות קורס חדש")])]));
  };
  const select = (name, label, options) => h("div", {}, h("label", { for: name }, label), h("select", { id: name, onchange: (e) => { seen[name] = e.target.value; draw(); } },
    [["", "הכול"], ...options].map(([k, t]) => h("option", { value: k, selected: seen[name] === k }, t))));
  draw();
  show("קטלוג", h("h1", {}, "קטלוג הקורסים"), h("p", { class: "soft" }, "קורסים בכל תחום ובכל רמה. שיעורים מוכנים נפתחים מיד ובחינם."),
    h("div", { class: "filters" }, h("div", {}, h("label", { for: "cq" }, "חיפוש"), h("input", { id: "cq", type: "search", value: seen.q, oninput: (e) => { seen.q = e.target.value; draw(); } })),
      select("field", "תחום", c.fields.map((f) => [f.id, f.name])), select("level", "רמה", Object.entries(LEVELS))), count, list);
}

async function catalogCourse(v, id) {
  const c = await api("GET", `/catalog/${encodeURIComponent(id)}`);
  if (v !== view) return;
  const err = errorLine(), b = h("button", { class: "btn main" }, me ? "התחלת הקורס" : "הרשמה והתחלת הקורס");
  b.onclick = action(b, err, async () => {
    if (!me) { afterLogin = `catalog/${id}`; go("register"); return; }
    go(`course/${(await api("POST", `/catalog/${id}/start`)).id}`);
  });
  show(c.title, h("article", { class: "sheet page" }, h("header", { class: "lesson-head" }, h("p", {}, h("a", { href: "#/catalog" }, "חזרה לקטלוג")), h("h1", {}, c.title),
    h("p", { class: "soft num" }, `קורס, רמה: ${LEVELS[c.level]}. ${c.lessons.length} שיעורים ומבחן מסכם.`), h("p", { class: "prose" }, c.description)),
  h("div", { class: "aims" }, points("בסוף הקורס תדעו", c.outcomes), points("ידע קודם", c.prerequisites)), h("div", { class: "go" }, b, err),
  h("section", { class: "part" }, h("h2", {}, "שיעורים"), h("ol", { class: "units" }, c.lessons.map((l, i) => h("li", { class: "unit" }, h("h3", {}, `${i + 1}. ${l.title}`),
    h("p", { class: "soft" }, l.goal, l.ready && ". מוכן לקריאה מיד")))))));
}

const points = (title, items) => items.length > 0 && h("div", {}, h("h3", {}, title), h("ul", {}, items.map((x) => h("li", { dir: "auto" }, x))));

/** Shows a waiting page and asks again until the teacher has finished. */
function waiting(v, title, text, again) {
  show(title, h("article", { class: "sheet page" }, h("header", { class: "lesson-head" }, h("h1", { dir: "auto" }, title)), h("p", { class: "writing", role: "status" }, `${text} `)));
  setTimeout(() => v === view && again().catch(fail), 2000);
}

async function course(v, id) {
  const c = await api("GET", `/courses/${encodeURIComponent(id)}`);
  pricing = await api("GET", "/pricing");
  if (v !== view) return;
  if (c.status === "pending") { waiting(v, c.topic, "המורה בונה את תוכנית הקורס. זה לוקח בערך דקה, ואפשר גם לחזור לכאן אחר כך.", () => course(v, id)); return; }
  if (c.status === "failed") {
    draft = { topic: c.topic, level: c.level, action: "course" };
    show(c.topic, h("div", { class: "narrow" }, h("h1", {}, "הקורס לא נבנה"), h("p", {}, c.problem || "המורה לא הצליח להשלים את התוכנית.", " הנושא נשמר, ואפשר לנסות שוב."), h("a", { class: "btn main", href: "#/" }, "ניסיון נוסף")));
    return;
  }
  const done = c.lessons.filter((l) => l.status === "done").length, next = c.lessons.findIndex((l) => !l.status && (l.ready || pricing.teacher_ready)) + 1;
  const err = errorLine();
  const write = (n, cls, text) => {
    const b = h("button", { class: cls }, text);
    b.onclick = action(b, err, () => startCourseLesson(c, n));
    return b;
  };
  const units = c.lessons.map((l, i) => h("li", { class: "unit" }, l.status === "done" && h("span", { class: "pen mark", role: "img", "aria-label": "נלמד" }, "✓"),
    h("h3", { dir: "auto" }, `${i + 1}. `, l.session_id ? h("a", { href: `#/lesson/${l.session_id}` }, l.title) : l.title),
    h("p", { class: "soft", dir: "auto" }, l.goal, l.best_score != null && `. ${l.best_score}% במבחן`),
    l.status === "pending" ? h("p", { class: "soft" }, "בכתיבה") : !l.status && !l.ready && !pricing.teacher_ready ? h("p", { class: "soft" }, "עוד לא מוכן.") : !l.status && (i + 1 === next ? write(i + 1, "btn main", "התחלת השיעור") : write(i + 1, "link", "דילוג לשיעור הזה"))));
  const del = h("button", { class: "link danger" }, "מחיקת הקורס");
  del.onclick = action(del, err, async () => {
    if (!(await confirmBox("למחוק את הקורס?", "יימחקו כל השיעורים, המבחנים והכרטיסיות שלו. אי אפשר לשחזר.", "מחיקת הקורס"))) return;
    await api("DELETE", `/courses/${c.id}`);
    toast("הקורס נמחק");
    go("library");
  });
  const active = c.exams.find((e) => e.status !== "graded"), graded = c.exams.filter((e) => e.status === "graded");
  const start = h("button", { class: "btn main" }, graded.length ? "מבחן חדש" : "הכנת המבחן");
  start.onclick = action(start, err, async () => go(`exam/${(await api("POST", `/courses/${c.id}/exam`)).id}`));
  show(c.title, h("article", { class: "sheet page" },
    h("header", { class: "lesson-head" }, h("h1", { dir: "auto" }, c.title), h("p", { class: "soft num" }, `קורס, רמה: ${LEVELS[c.level]}. ${done} מתוך ${c.lessons.length} שיעורים נלמדו.`), h("p", { class: "prose", dir: "auto" }, c.description)),
    h("div", { class: "aims" }, points("בסוף הקורס תדעו", c.outcomes), points("ידע קודם", c.prerequisites)),
    h("section", { class: "part" }, h("h2", {}, "שיעורים"), h("ol", { class: "units" }, units)),
    h("section", { class: "part" }, h("h2", {}, "מבחן מסכם"),
      graded.map((e) => h("p", {}, h("a", { href: `#/exam/${e.id}` }, `ציון ${e.score}`), h("span", { class: "soft" }, `, ${date(e.created_at)}`))),
      active ? h("a", { class: "btn main", href: `#/exam/${active.id}` }, "למבחן") : done < c.lessons.length
        ? h("p", { class: "soft" }, "המבחן נפתח אחרי שלומדים את כל השיעורים. שש שאלות רב־ברירה ושתי שאלות פתוחות, 100 נקודות.") : start, err),
    h("div", { class: "part" }, del)));
  if (c.lessons.some((l) => l.status === "pending")) setTimeout(() => v === view && course(v, id).catch(fail), 4000);
}

async function exam(v, id) {
  const e = await api("GET", `/exams/${encodeURIComponent(id)}`);
  if (v !== view) return;
  const title = `מבחן: ${e.title}`, back = h("a", { href: `#/course/${e.course_id}` }, "חזרה לקורס");
  if (e.status === "pending") { waiting(v, title, "המורה כותב את המבחן. זה לוקח דקה או שתיים.", () => exam(v, id)); return; }
  if (e.status === "grading") { waiting(v, title, "המורה בודק את התשובות. זה לוקח בערך דקה.", () => exam(v, id)); return; }
  if (e.status === "failed") { show(title, h("div", { class: "narrow" }, h("h1", {}, "המבחן לא נכתב"), h("p", {}, e.problem || "המורה לא הצליח להשלים את המבחן.", " אפשר לבקש מבחן חדש מעמוד הקורס."), back)); return; }
  const graded = e.status === "graded", old = e.answers || { choices: [], open: [] }, err = errorLine();
  const key = `exam-${id}`;
  let saved = old;
  if (!graded) try { saved = JSON.parse(localStorage.getItem(key)) || old; } catch { /* storage may be blocked */ }
  const mc = e.multiple.map((q, i) => {
    const el = h("fieldset", { class: "q" }, h("legend", { dir: "auto" }, `${i + 1}. `, rich(q.prompt), h("span", { class: "soft" }, " (10 נקודות)")),
      choices(`m${i}`, q.options.map((o, j) => [String(j), rich(o)]), String(saved.choices[i] ?? "")));
    if (graded) {
      const ok = old.choices[i] === q.correct;
      el.prepend(h("span", { class: "pen mark", role: "img", "aria-label": ok ? "נכון" : "לא נכון" }, ok ? "✓" : "✗"));
      el.querySelectorAll(".choice")[q.correct].classList.add("right");
      el.querySelectorAll("input").forEach((n) => { n.disabled = true; });
      el.append(h("p", { class: "why", dir: "auto" }, rich(q.explanation)));
    }
    return el;
  });
  const open = e.open.map((q, i) => h("div", { class: "q" },
    graded && h("span", { class: "pen mark num", role: "img", "aria-label": `${e.grades[i].points} נקודות` }, String(e.grades[i].points)),
    h("label", { for: `o${i}`, dir: "auto" }, `${i + 7}. `, rich(q.prompt), h("span", { class: "soft" }, " (20 נקודות)")),
    graded ? [h("p", { class: "answer", dir: "auto" }, old.open[i].trim() || "לא נכתבה תשובה"), h("h3", {}, "הערות המורה"), h("p", { dir: "auto" }, rich(e.grades[i].feedback)),
      h("details", {}, h("summary", {}, "תשובה לדוגמה ומה נבדק"), h("p", { dir: "auto" }, rich(q.model_answer)), h("ul", {}, q.rubric.map((x) => h("li", { dir: "auto" }, rich(x)))))]
      : h("div", { class: "field" }, h("textarea", { id: `o${i}`, name: `o${i}`, rows: 9, maxlength: "8000", dir: "auto" }, saved.open[i] || ""))));
  const head = h("header", { class: "lesson-head" }, h("p", {}, back), h("h1", { dir: "auto" }, title));
  if (graded) {
    show(title, h("article", { class: "sheet page" }, head, h("p", { class: "pen grade" }, `${e.score} מתוך 100`),
      h("p", { class: "soft" }, "הציון ניתן על ידי מורה AI, והוא נועד ללמידה עצמית. הוא לא ציון של מוסד אקדמי."), mc, open));
    return;
  }
  const submit = h("button", { class: "btn main go" }, "הגשת המבחן");
  const form = h("form", {}, mc, open, submit, err);
  const read = () => ({ choices: mc.map((_, i) => (form.elements[`m${i}`].value === "" ? -1 : Number(form.elements[`m${i}`].value))), open: open.map((_, i) => form.elements[`o${i}`].value) });
  form.addEventListener("input", () => { try { localStorage.setItem(key, JSON.stringify(read())); } catch { /* storage may be blocked */ } });
  form.addEventListener("submit", action(submit, err, async () => {
    const a = read(), empty = a.choices.filter((x) => x < 0).length + a.open.filter((x) => !x.trim()).length;
    if (empty && !(await confirmBox("להגיש עם שאלות ריקות?", `${empty === 1 ? "שאלה אחת עוד ריקה" : `${empty} שאלות עוד ריקות`}, והן יקבלו 0 נקודות.`, "הגשת המבחן"))) return;
    await api("POST", `/exams/${id}/submit`, a);
    try { localStorage.removeItem(key); } catch { /* storage may be blocked */ }
    await exam(v, id);
    scrollTo(0, 0);
  }));
  show(title, h("article", { class: "sheet page" }, head, e.answers && h("p", { class: "warn", role: "status" }, `הבדיקה לא הושלמה, אבל התשובות נשמרו. אפשר להגיש שוב. ${e.problem || ""}`),
    h("p", { class: "soft" }, "100 נקודות, בלי הגבלת זמן. התשובות נשמרות בדפדפן הזה תוך כדי כתיבה."), form));
}

async function cards(v) {
  const { cards: due, next_due } = await api("GET", "/cards/due");
  if (v !== view) return;
  const total = due.length;
  const next = () => {
    const c = due[0];
    if (!c) {
      show("חזרה", h("div", { class: "narrow" }, h("h1", {}, total ? "סיימנו להיום" : "אין כרטיסיות לחזרה"),
        h("p", { class: "soft" }, total ? `${total === 1 ? "חזרת על כרטיסייה אחת" : `חזרת על ${total} כרטיסיות`}. הן יחזרו כשיגיע הזמן.`
          : next_due ? `הכרטיסייה הבאה תחזור ב-${date(next_due)}.` : "כרטיסיות נוצרות מתוך שיעור, בכפתור ״הכנת מבחן וכרטיסיות״."), h("a", { class: "btn main", href: "#/library" }, "הלימודים שלי")));
      return;
    }
    const box = h("div", { class: "sheet card" }, h("div", { dir: "auto" }, rich(c.front)));
    const buttons = h("div", { class: "row" });
    const flip = h("button", { class: "btn main", onclick() {
      box.append(h("hr"), h("div", { dir: "auto" }, rich(c.back)));
      buttons.replaceChildren(...[["again", "לא זכרתי"], ["good", "זכרתי"], ["easy", "זכרתי בקלות"]].map(([g, t]) => {
        const b = h("button", { class: "btn" }, t);
        b.onclick = action(b, null, async () => { await api("POST", `/cards/${c.id}/review`, { grade: g }); due.shift(); if (v === view) next(); });
        return b;
      }));
      buttons.firstChild.focus();
    } }, "הצגת התשובה");
    buttons.append(flip);
    show("חזרה", h("div", { class: "narrow" }, h("h1", {}, "חזרה"), h("p", { class: "soft num" }, `${due.length === 1 ? "נשארה כרטיסייה אחת" : `נשארו ${due.length} כרטיסיות`}. מתוך השיעור: ${c.topic}`), box, buttons));
    flip.focus();
  };
  next();
}

// ---------- credits and account ----------

async function creditsPage(v) {
  const [packs, ledger, p] = await Promise.all([api("GET", "/packages"), api("GET", "/ledger"), api("GET", "/pricing")]);
  if (v !== view) return;
  const err = errorLine();
  show("קרדיטים", h("section", {}, h("h1", {}, credits(me.balance)),
    h("p", { class: "soft" }, `שיעור מלא עולה ${credits(p.prices.learn)}, סיכום לשיתוף ${credits(p.prices.share)}, תוכנית תמחור ${credits(p.prices.price)} ושאלה למורה ${credits(p.prices.ask)}. בשעות עמוסות מחיר השיעורים עולה בעד 20%, והמחיר המדויק מופיע על הכפתור לפני שמתחילים.`)),
  h("section", {}, h("h2", {}, "טעינת קרדיטים"), h("div", { class: "packs num" }, packs.map((k) => {
    const b = h("button", { class: "btn main" }, `תשלום ${money(k.amount)}`);
    b.onclick = action(b, err, async () => { location.assign((await api("POST", "/payments/checkout", { package_id: k.id, origin_url: location.origin })).url); });
    return h("div", {}, h("h3", {}, k.name), h("strong", {}, nf.format(k.credits)), h("p", { class: "soft" }, "קרדיטים"), b);
  })), err, h("p", { class: "soft small go" }, "התשלום מתבצע בעמוד המאובטח של Stripe. פרטי הכרטיס לא עוברים דרכנו.")),
  h("section", {}, h("h2", {}, "תנועות אחרונות"), table(["תאריך", "פעולה", "פירוט", "קרדיטים"], ledger.map((x) => [shortDate(x.created_at), KINDS[x.kind] || x.kind, x.note || "",
    h("bdi", { dir: "ltr", class: x.amount > 0 ? "plus" : "" }, `${x.amount > 0 ? "+" : "−"}${nf.format(Math.abs(x.amount))}`)]))));
}

const table = (heads, rows) => h("div", { class: "scroll" }, h("table", { class: "table num" }, h("thead", {}, h("tr", {}, heads.map((t) => h("th", { scope: "col" }, t)))),
  h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c) => h("td", {}, c)))))));

async function returnFromPayment(id) {
  history.replaceState(null, "", "/#/credits");
  for (let i = 0; i < 10; i++) {
    const p = await api("GET", `/payments/status/${encodeURIComponent(id)}`);
    if (p.credited) { await refreshMe(); toast(`התשלום התקבל. נוספו ${credits(p.credits)}.`); return; }
    await new Promise((r) => setTimeout(r, 2000));
  }
  toast("התשלום עוד בבדיקה. הקרדיטים יתווספו לבד ברגע שהוא יאושר.");
}

function account() {
  const err = errorLine(), save = h("button", { class: "btn main" }, "שינוי סיסמה");
  const form = h("form", { class: "sheet" }, h("h2", {}, "סיסמה"), h("p", { class: "soft" }, "אחרי השינוי תתבצע יציאה מכל שאר המכשירים."),
    field("הסיסמה הנוכחית", { name: "current", type: "password", autocomplete: "current-password" }),
    field("סיסמה חדשה, לפחות 8 תווים", { name: "password", type: "password", autocomplete: "new-password", minlength: "8" }), save, err);
  form.addEventListener("submit", action(save, err, async () => { await api("POST", "/auth/password", Object.fromEntries(new FormData(form))); form.reset(); toast("הסיסמה שונתה"); }));
  const out = h("button", { class: "btn" }, "יציאה מהחשבון");
  out.onclick = action(out, null, async () => { await api("POST", "/auth/logout"); me = null; drawTop(); go(""); });
  show("חשבון", h("div", { class: "narrow" }, h("div", { class: "row split" }, h("h1", {}, me.name), out), h("p", { class: "soft" }, h("bdi", {}, me.email)), form));
}

function authPage(kind) {
  const reg = kind === "register", err = errorLine(), b = h("button", { class: "btn main" }, reg ? "פתיחת חשבון" : "כניסה");
  const form = h("form", { class: "sheet" },
    reg && field("שם", { name: "name", autocomplete: "name", maxlength: "80" }),
    field("אימייל", { name: "email", type: "email", autocomplete: "email", dir: "ltr" }),
    field(reg ? "סיסמה, לפחות 8 תווים" : "סיסמה", { name: "password", type: "password", dir: "ltr", autocomplete: reg ? "new-password" : "current-password", minlength: reg ? "8" : null }), b, err);
  form.addEventListener("submit", action(b, err, async () => {
    me = await api("POST", `/auth/${kind}`, Object.fromEntries(new FormData(form)));
    drawTop();
    if (reg) toast(pricing.payments ? `החשבון נפתח. קיבלת ${credits(me.balance)} במתנה.` : "החשבון נפתח");
    go(afterLogin);
    afterLogin = "";
  }));
  show(reg ? "הרשמה" : "כניסה", h("div", { class: "narrow" }, h("h1", {}, reg ? "הרשמה" : "כניסה"),
    h("p", { class: "soft" }, draft ? `הנושא ״${draft.topic}״ מחכה לך אחרי ה${reg ? "הרשמה" : "כניסה"}.` : reg ? "ההרשמה חינם, בלי כרטיס אשראי." : "טוב לראות אותך שוב."), form,
    h("p", { class: "row go" }, reg ? h("a", { href: "#/login" }, "כבר יש לי חשבון") : [h("a", { href: "#/register" }, "פתיחת חשבון"), h("a", { href: "#/forgot" }, "שכחתי סיסמה")])));
}

function forgot() {
  const err = errorLine(), b = h("button", { class: "btn main" }, "שליחת קישור");
  const form = h("form", { class: "sheet" }, field("אימייל", { name: "email", type: "email", autocomplete: "email", dir: "ltr" }), b, err);
  form.addEventListener("submit", action(b, err, async () => {
    await api("POST", "/auth/forgot", Object.fromEntries(new FormData(form)));
    form.replaceChildren(h("p", { role: "status" }, "אם יש חשבון עם הכתובת הזו, נשלח אליה קישור. הוא תקף לשעה."));
  }));
  show("איפוס סיסמה", h("div", { class: "narrow" }, h("h1", {}, "איפוס סיסמה"), h("p", { class: "soft" }, "נשלח לך קישור לבחירת סיסמה חדשה."), form));
}

function reset(_, token) {
  const err = errorLine(), b = h("button", { class: "btn main" }, "שמירת הסיסמה");
  const form = h("form", { class: "sheet" }, field("סיסמה חדשה, לפחות 8 תווים", { name: "password", type: "password", autocomplete: "new-password", minlength: "8" }), b, err);
  form.addEventListener("submit", action(b, err, async () => { await api("POST", "/auth/reset", { token, password: new FormData(form).get("password") }); await refreshMe(); toast("הסיסמה נשמרה"); go(""); }));
  show("סיסמה חדשה", h("div", { class: "narrow" }, h("h1", {}, "סיסמה חדשה"), form));
}

// ---------- admin ----------

async function adminPage(v) {
  const [o, first] = await Promise.all([api("GET", "/admin/overview"), api("GET", "/admin/users")]);
  if (v !== view) return;
  const missing = [["teacher", "מורה AI (ANTHROPIC_API_KEY)"], ["payments", "תשלומים (STRIPE_SECRET_KEY)"], ["webhook", "אישור תשלום אוטומטי (STRIPE_WEBHOOK_SECRET)"], ["email", "אימייל לאיפוס סיסמה (SMTP_HOST)"]].filter(([k]) => !o.setup[k]).map(([, t]) => t);
  const holder = h("div", {});
  let last = "";
  const load = async (q) => { last = q; draw(await api("GET", `/admin/users?q=${encodeURIComponent(q)}`)); };
  const draw = (rows) => holder.replaceChildren(table(["שם", "אימייל", "שיעורים", "הצטרפות", ...(pricing.payments ? ["קרדיטים", ""] : [])], rows.map((u) => [u.name, h("bdi", {}, u.email), String(u.lessons), shortDate(u.created_at), ...(!pricing.payments ? [] : [nf.format(u.balance), h("button", { class: "link", onclick: () => editCredits(u, () => load(last)) }, "עדכון קרדיטים")])])));
  draw(first);
  let timer;
  show("ניהול", h("h1", {}, "ניהול"), missing.length > 0 && h("p", { class: "warn go" }, `עוד לא מוגדר: ${missing.join(", ")}. ההגדרות נמצאות בקובץ ‎.env‎ שבתיקיית הפרויקט`),
    h("div", { class: "go" }, table(["", "סך הכול", "ב-7 הימים האחרונים"], [["משתמשים", nf.format(o.users), nf.format(o.users_week)], ["שיעורים", nf.format(o.lessons), nf.format(o.lessons_week)],
      ["קורסים", nf.format(o.courses), nf.format(o.courses_week)], ...(pricing.payments ? [["הכנסות", money(o.income), money(o.income_week)]] : []), ["שיעורים שנכשלו", "", nf.format(o.failed_week)]])),
    h("p", { class: "soft num go" }, `היום נשלחו למורה ${nf.format(o.today)} בקשות, מתוך מכסה של ${nf.format(o.today_limit)} לכל האתר.`),
    h("section", { class: "go" }, h("h2", {}, "משתמשים"), h("div", { class: "field go" }, h("label", { for: "users" }, "חיפוש לפי שם או אימייל"),
      h("input", { id: "users", type: "search", oninput: (e) => { clearTimeout(timer); timer = setTimeout(() => load(e.target.value).catch(fail), 250); } })), holder));
}

function editCredits(u, done) {
  const err = errorLine(), b = h("button", { class: "btn main" }, "עדכון");
  const form = h("form", {}, field("כמות (מינוס להורדה)", { name: "amount", type: "number", step: "0.01", dir: "ltr" }), field("סיבה, תופיע אצל המשתמש", { name: "note", maxlength: "200" }),
    h("div", { class: "row" }, b, h("button", { class: "btn", type: "button", onclick: () => d.close() }, "ביטול")), err);
  const d = h("dialog", { "aria-label": "עדכון קרדיטים" }, h("h2", {}, `קרדיטים של ${u.name}`), h("p", { class: "soft" }, `יתרה: ${nf.format(u.balance)}`), form);
  form.addEventListener("submit", action(b, err, async () => {
    const f = new FormData(form);
    await api("POST", `/admin/users/${u.id}/credits`, { amount: Number(f.get("amount")), note: f.get("note") });
    d.close();
    toast("הקרדיטים עודכנו");
    if (u.id === me.id) refreshMe();
    await done();
  }));
  d.addEventListener("close", () => d.remove());
  document.body.append(d);
  d.showModal();
}

// ---------- navigation ----------

const PUBLIC = { "": home, catalog, login: () => authPage("login"), register: () => authPage("register"), forgot, reset, s: sharedLesson };
const PRIVATE = { lesson, library, course, exam, cards, account, admin: adminPage };

function fail(e) {
  if (e.status === 401) return;
  if (!(e instanceof ApiError)) console.error(e);
  show("שגיאה", h("div", { class: "narrow" }, h("h1", {}, e.status === 404 ? "לא מצאנו את זה" : "העמוד לא נטען"), h("p", {}, e instanceof ApiError ? e.message : "רעננו את הדף ונסו שוב."),
    h("div", { class: "row" }, h("button", { class: "btn main", onclick: route }, "ניסיון נוסף"), h("a", { class: "btn", href: "#/" }, "לדף הבית"))));
}

async function route() {
  const v = ++view, [, name = "", arg] = location.hash.split("/");
  if (local) pricing = await api("GET", "/pricing");
  drawTop();
  if (!me && PRIVATE[name]) { go("login"); return; }
  if (me && (name === "login" || name === "register")) { if (!afterLogin) go(""); return; }
  try { await (PUBLIC[name] || PRIVATE[name] || home)(v, arg); } catch (e) { if (v === view) fail(e); }
  if (v === view) { scrollTo(0, 0); if (document.activeElement === document.body) main.focus({ preventScroll: true }); }
}

// New lessons arrived while the page was open: draw it again, but never under a lesson being written or a person typing.
addEventListener("galn-catalog", async () => {
  if (!["catalog", "course"].includes(location.hash.split("/")[1]) || main.querySelector("[aria-busy]") || document.activeElement?.matches("input, select, textarea")) return;
  const y = scrollY;
  await route();
  scrollTo(0, y);
});
addEventListener("hashchange", () => { if (location.hash === "#main") return; route(); });
$("top").previousElementSibling.addEventListener("click", (e) => { e.preventDefault(); main.focus(); });

(async () => {
  try {
    pricing = await api("GET", "/pricing");
    if (pricing.payments) PRIVATE.credits = creditsPage;
    if (local) PRIVATE.settings = () => local.settings({ h, show, field, choices, action, errorLine, toast, confirmBox });
    await refreshMe();
  } catch (e) { fail(e); return; }
  const paid = new URLSearchParams(location.search).get("payment");
  if (paid && me && pricing.payments) returnFromPayment(paid).then(() => { if (location.hash === "#/credits") route(); }).catch((e) => toast(e.message));
  await route();
})();
