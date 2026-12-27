"""Lessons, follow-up questions, quizzes, flashcards, share links and personal stats."""
import asyncio
import json
import logging
import secrets
import time
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import config, db, teacher
from .auth import current_user

router = APIRouter(prefix="/api")
log = logging.getLogger("galn")
TZ = ZoneInfo("Asia/Jerusalem")

BASE_PRICES = {"learn": 500, "price": 900, "share": 300}
ASK_PRICE = 50
FAILED = "המורה לא הצליח להשלים את הבקשה. " + ("הקרדיטים הוחזרו, אפשר לנסות שוב." if config.PAYMENTS else "אפשר לנסות שוב.")
Level = Literal["beginner", "intermediate", "advanced", "university"]
_running: set[asyncio.Task] = set()  # keeps background work from being garbage-collected


class LessonIn(BaseModel):
    topic: str = Field(min_length=1, max_length=300)
    level: Level = "beginner"
    max_price: float | None = None  # the price the user saw; we never charge more than it


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class QuizIn(BaseModel):
    answers: list[int] = Field(min_length=5, max_length=5)


class ReviewIn(BaseModel):
    grade: Literal["again", "good", "easy"]


# ---------- prices ----------

def prices(c) -> dict[str, int]:
    """Prices rise gently with demand in the last hour, by 20% at most."""
    n = c.execute("SELECT COUNT(*) FROM sessions WHERE created_at > ?", (time.time() - 3600,)).fetchone()[0]
    factor = 100 + min(20, n // 25)
    return {k: v * factor // 100 // 10 * 10 for k, v in BASE_PRICES.items()}


@router.get("/pricing")
def pricing():
    with db.connect() as c:
        return {"prices": {**{k: db.credits(v) for k, v in prices(c).items()}, "ask": db.credits(ASK_PRICE)},
                "signup_bonus": db.credits(config.SIGNUP_BONUS), "teacher_ready": teacher.ready(), "payments": config.PAYMENTS}


# ---------- running paid work ----------

def require_teacher() -> None:
    if not teacher.ready():
        raise HTTPException(503, "המורה עוד לא מחובר: חסר מפתח API בהגדרות השרת (ANTHROPIC_API_KEY).")


def use(c, user: dict) -> None:
    """Count one request to the teacher against the daily limits. Admins skip the personal one."""
    day = time.time() - 86400
    mine, everyone = c.execute("SELECT COALESCE(SUM(user_id=?),0), COUNT(*) FROM usage WHERE at>?", (user["id"], day)).fetchone()
    if not config.PAYMENTS and user["role"] != "admin" and mine >= config.USER_DAILY_LIMIT:
        raise HTTPException(429, f"הגעתם למכסה היומית של {config.USER_DAILY_LIMIT} בקשות למורה. אפשר להמשיך לקרוא ולתרגל, ולחזור מחר.")
    if everyone >= config.SITE_DAILY_LIMIT:
        raise HTTPException(429, "המורה עמוס מאוד היום והגיע למכסה היומית של האתר. נסו שוב מחר.")
    c.execute("INSERT INTO usage VALUES(?,?)", (user["id"], time.time()))


def spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _running.add(task)
    task.add_done_callback(_running.discard)
    return task


async def produce(table: str, row_id: str, source, queue: asyncio.Queue) -> None:
    """Write the text, save it, or refund. Runs apart from the request, so closing the tab loses nothing."""
    column = "content" if table == "sessions" else "answer"
    parts: list[str] = []
    try:
        async for text in source:
            if isinstance(text, tuple):  # ("status", ...) or ("final", ...)
                if text[0] == "final":
                    parts = [text[1]]
                else:
                    queue.put_nowait(text)
                continue
            parts.append(text)
            queue.put_nowait(("text", text))
        with db.tx() as c:
            saved = c.execute(f"UPDATE {table} SET {column}=?, status='done' WHERE id=? AND status='pending'",
                              ("".join(parts), row_id)).rowcount
        queue.put_nowait(("done", None) if saved else ("error", FAILED))
    except BaseException as e:
        db.refund_unfinished(table, row_id)
        queue.put_nowait(("error", FAILED))
        if isinstance(e, asyncio.CancelledError):
            raise
        log.error("teacher failed on %s %s: %s", table, row_id, e, exc_info=not isinstance(e, teacher.TeacherError))


def sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def stream_response(table: str, row_id: str, source, result) -> StreamingResponse:
    queue: asyncio.Queue = asyncio.Queue()
    spawn(produce(table, row_id, source, queue))

    async def events():
        yield sse("start", {"id": row_id})
        while True:
            try:
                kind, data = await asyncio.wait_for(queue.get(), 15)
            except TimeoutError:
                yield ": still working\n\n"
                continue
            if kind in ("text", "status"):
                yield sse(kind, data)
            elif kind == "done":
                yield sse("done", result())
                return
            else:
                yield sse("error", {"detail": data})
                return

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def begin(user: dict, action: str, topic: str, level: str, max_price: float | None = None, course=(None, None)) -> str:
    require_teacher()
    topic = " ".join(topic.split())
    if not topic:
        raise HTTPException(400, "צריך לכתוב נושא")
    sid = db.new_id()
    with db.tx() as c:
        use(c, user)
        price = prices(c)[action] if config.PAYMENTS else 0
        if max_price is not None and price > round(max_price * 100):
            raise HTTPException(409, f"המחיר התעדכן ל-{db.credits(price):g} קרדיטים. אשרו שוב כדי להמשיך.")
        c.execute("INSERT INTO sessions(id,user_id,action,topic,level,price,status,created_at,course_id,lesson_no) "
                  "VALUES(?,?,?,?,?,?,'pending',?,?,?)", (sid, user["id"], action, topic, level, price, time.time(), *course))
        db.add_credits(c, user["id"], -price, action, sid, topic)
    return sid


def own_session(user_id: str, sid: str) -> dict:
    with db.connect() as c:
        row = c.execute("SELECT * FROM sessions WHERE id=? AND user_id=? AND status!='failed'",
                        (sid, user_id)).fetchone()
    if not row:
        raise HTTPException(404, "השיעור לא נמצא")
    return dict(row)


def finished_session(user_id: str, sid: str) -> dict:
    s = own_session(user_id, sid)
    if s["status"] != "done":
        raise HTTPException(409, "השיעור עוד נכתב. נסו שוב בעוד רגע.")
    return s


def session_out(s: dict) -> dict:
    return {"id": s["id"], "action": s["action"], "topic": s["topic"], "level": s["level"], "content": s["content"],
            "revenue": db.credits(s["price"]), "status": s["status"], "share_id": s["share_id"],
            "created_at": s["created_at"], "course_id": s["course_id"], "lesson_no": s["lesson_no"]}


async def run_whole(user: dict, action: str, body: LessonIn) -> dict:
    sid = begin(user, action, body.topic, body.level, body.max_price)
    queue: asyncio.Queue = asyncio.Queue()
    task = spawn(produce("sessions", sid, teacher.lesson(action, body.topic, body.level), queue))
    await asyncio.shield(task)
    try:
        return session_out(own_session(user["id"], sid))
    except HTTPException:
        raise HTTPException(502, FAILED)


@router.post("/learn")
async def learn(body: LessonIn, user: dict = Depends(current_user)):
    return await run_whole(user, "learn", body)


@router.post("/price")
async def price_plan(body: LessonIn, user: dict = Depends(current_user)):
    return await run_whole(user, "price", body)


@router.post("/share")
async def share_text(body: LessonIn, user: dict = Depends(current_user)):
    return await run_whole(user, "share", body)


@router.post("/{action}/stream")
async def stream_lesson(action: Literal["learn", "price", "share"], body: LessonIn, user: dict = Depends(current_user)):
    sid = begin(user, action, body.topic, body.level, body.max_price)
    return stream_response("sessions", sid, teacher.lesson(action, body.topic, body.level),
                           lambda: session_out(own_session(user["id"], sid)))


# ---------- library ----------

@router.get("/sessions")
def sessions(q: str = "", user: dict = Depends(current_user)):
    like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with db.connect() as c:
        rows = c.execute(
            "SELECT id, action, topic, level, status, share_id, price, created_at, "
            "(SELECT MAX(score*100/total) FROM quiz_results r WHERE r.session_id=s.id) best "
            "FROM sessions s WHERE user_id=? AND course_id IS NULL AND status!='failed' AND topic LIKE ? ESCAPE '\\' "
            "ORDER BY created_at DESC LIMIT 200", (user["id"], like)).fetchall()
    return [{**{k: r[k] for k in ("id", "action", "topic", "level", "status", "share_id", "created_at")},
             "revenue": db.credits(r["price"]), "best_score": r["best"]} for r in rows]


@router.get("/sessions/{sid}")
def session(sid: str, user: dict = Depends(current_user)):
    s = own_session(user["id"], sid)
    with db.connect() as c:
        msgs = c.execute("SELECT id, question, answer FROM messages WHERE session_id=? AND status='done' "
                         "ORDER BY created_at", (sid,)).fetchall()
    return {**session_out(s), "messages": [dict(m) for m in msgs], "practice": practice_out(sid)}


@router.delete("/sessions/{sid}")
def delete_session(sid: str, user: dict = Depends(current_user)):
    finished_session(user["id"], sid)
    with db.tx() as c:
        if c.execute("SELECT 1 FROM messages WHERE session_id=? AND status='pending'", (sid,)).fetchone():
            raise HTTPException(409, "המורה עוד עונה על שאלה בשיעור הזה. נסו שוב בעוד רגע.")
        c.execute("DELETE FROM sessions WHERE id=?", (sid,))
    return {"ok": True}


@router.post("/sessions/{sid}/ask/stream")
async def ask(sid: str, body: AskIn, user: dict = Depends(current_user)):
    require_teacher()
    s, question, mid = finished_session(user["id"], sid), body.question.strip(), db.new_id()
    if not question:
        raise HTTPException(400, "צריך לכתוב שאלה")
    with db.tx() as c:
        history = c.execute("SELECT question, answer FROM messages WHERE session_id=? AND status='done' "
                            "ORDER BY created_at DESC LIMIT 10", (sid,)).fetchall()[::-1]
        use(c, user)
        price = ASK_PRICE if config.PAYMENTS else 0
        c.execute("INSERT INTO messages VALUES(?,?,?,'',?,'pending',?)", (mid, sid, question, price, time.time()))
        db.add_credits(c, user["id"], -price, "ask", mid, s["topic"])
    return stream_response("messages", mid, teacher.answer(s, history, question), lambda: {"id": mid})


# ---------- quiz and flashcards ----------

def practice_out(sid: str) -> dict | None:
    with db.connect() as c:
        qs = c.execute("SELECT prompt, options FROM questions WHERE session_id=? ORDER BY pos", (sid,)).fetchall()
        if not qs:
            return None
        n = c.execute("SELECT COUNT(*) FROM cards WHERE session_id=?", (sid,)).fetchone()[0]
    # The right answers stay on the server until the quiz is submitted.
    return {"questions": [{"prompt": q["prompt"], "options": json.loads(q["options"])} for q in qs], "cards": n}


def save_practice(c, sid: str, user_id: str, p) -> None:
    c.executemany("INSERT INTO questions VALUES(?,?,?,?,?,?,?)",
                  [(db.new_id(), sid, i, q.prompt, json.dumps(q.options, ensure_ascii=False), q.correct, q.explanation)
                   for i, q in enumerate(p.questions)])
    c.executemany("INSERT INTO cards(id,session_id,user_id,front,back,due_at) VALUES(?,?,?,?,?,?)",
                  [(db.new_id(), sid, user_id, k.front, k.back, time.time()) for k in p.cards])


async def write_practice(s: dict) -> None:
    try:
        p = await teacher.practice(s)
        with db.tx() as c:
            if not c.execute("SELECT 1 FROM sessions WHERE id=?", (s["id"],)).fetchone():
                return
            save_practice(c, s["id"], s["user_id"], p)
    finally:
        with db.tx() as c:
            c.execute("DELETE FROM practice_locks WHERE session_id=?", (s["id"],))


@router.post("/sessions/{sid}/practice")
async def make_practice(sid: str, user: dict = Depends(current_user)):
    """Included in the lesson price. Made once and then reused."""
    s = finished_session(user["id"], sid)
    if s["action"] != "learn":
        raise HTTPException(400, "תרגול זמין לשיעורים מלאים")
    if existing := practice_out(sid):
        return existing
    require_teacher()
    key = f"practice:{sid}"
    with db.tx() as c:
        c.execute("DELETE FROM practice_locks WHERE at < ?", (time.time() - 300,))
        if not c.execute("INSERT OR IGNORE INTO practice_locks VALUES(?,?)", (sid, time.time())).rowcount:
            raise HTTPException(409, "התרגול כבר בהכנה. נסו שוב בעוד רגע.")
        tries = c.execute("SELECT COUNT(*) FROM attempts WHERE key=?", (key,)).fetchone()[0]
        if tries >= 5:
            raise HTTPException(429, "הכנת התרגול נכשלה כמה פעמים. נסו שוב מאוחר יותר.")
        use(c, user)
        c.execute("INSERT INTO attempts VALUES(?,?)", (key, time.time()))
    try:
        await asyncio.shield(spawn(write_practice(s)))
    except teacher.TeacherError as e:
        log.error("practice failed on %s: %s", sid, e)
        raise HTTPException(502, "המורה לא הצליח להכין תרגול. אפשר לנסות שוב.")
    return practice_out(sid)


@router.post("/sessions/{sid}/quiz")
def grade_quiz(sid: str, body: QuizIn, user: dict = Depends(current_user)):
    finished_session(user["id"], sid)
    with db.tx() as c:
        qs = c.execute("SELECT correct, explanation FROM questions WHERE session_id=? ORDER BY pos", (sid,)).fetchall()
        if not qs:
            raise HTTPException(404, "עוד אין מבחן לשיעור הזה")
        results = [{"right": a == q["correct"], "correct": q["correct"], "explanation": q["explanation"]}
                   for a, q in zip(body.answers, qs)]
        score = sum(r["right"] for r in results)
        c.execute("INSERT INTO quiz_results(session_id,user_id,score,total,created_at) VALUES(?,?,?,?,?)",
                  (sid, user["id"], score, len(qs), time.time()))
    return {"score": score, "total": len(qs), "results": results}


@router.get("/cards/due")
def due_cards(user: dict = Depends(current_user)):
    with db.connect() as c:
        rows = c.execute("SELECT c.id, c.front, c.back, s.topic FROM cards c JOIN sessions s ON s.id=c.session_id "
                         "WHERE c.user_id=? AND c.due_at<=? ORDER BY c.due_at LIMIT 30",
                         (user["id"], time.time())).fetchall()
        nxt = c.execute("SELECT MIN(due_at) FROM cards WHERE user_id=?", (user["id"],)).fetchone()[0]
    return {"cards": [dict(r) for r in rows], "next_due": nxt}


@router.post("/cards/{cid}/review")
def review_card(cid: str, body: ReviewIn, user: dict = Depends(current_user)):
    """Spaced repetition: a card you know comes back later and later, one you missed comes back in 10 minutes."""
    with db.tx() as c:
        card = c.execute("SELECT * FROM cards WHERE id=? AND user_id=?", (cid, user["id"])).fetchone()
        if not card:
            raise HTTPException(404, "הכרטיסייה לא נמצאה")
        days, ease = card["interval_days"], card["ease"]
        if body.grade == "again":
            days, ease, wait = 0, max(1.3, ease - 0.2), 600
        else:
            if body.grade == "easy":
                ease = min(3.0, ease + 0.1)
                days = 4 if days == 0 else days * ease * 1.3
            else:
                days = 1 if days == 0 else 3 if days < 3 else days * ease
            days = min(days, 365)
            wait = days * 86400
        c.execute("UPDATE cards SET interval_days=?, ease=?, due_at=? WHERE id=?", (days, ease, time.time() + wait, cid))
    return {"interval_days": round(days, 1)}


# ---------- share links ----------

@router.post("/sessions/{sid}/share-link")
def share_link(sid: str, user: dict = Depends(current_user)):
    finished_session(user["id"], sid)
    with db.tx() as c:
        c.execute("UPDATE sessions SET share_id=COALESCE(share_id, ?) WHERE id=?", (secrets.token_urlsafe(12), sid))
        return {"share_id": c.execute("SELECT share_id FROM sessions WHERE id=?", (sid,)).fetchone()[0]}


@router.delete("/sessions/{sid}/share-link")
def stop_sharing(sid: str, user: dict = Depends(current_user)):
    finished_session(user["id"], sid)
    with db.tx() as c:
        c.execute("UPDATE sessions SET share_id=NULL WHERE id=?", (sid,))
    return {"ok": True}


@router.get("/shared/{share_id}")
def shared(share_id: str):
    with db.connect() as c:
        s = c.execute("SELECT topic, level, action, content, created_at FROM sessions WHERE share_id=? AND status='done'",
                      (share_id,)).fetchone()
    if not s:
        raise HTTPException(404, "הקישור לא קיים, או שהשיתוף הופסק")
    return dict(s)


# ---------- stats ----------

@router.get("/stats")
def stats(user: dict = Depends(current_user)):
    uid = user["id"]
    with db.connect() as c:
        done = c.execute("SELECT COUNT(*) n, COALESCE(SUM(price),0) spent FROM sessions WHERE user_id=? AND status='done'",
                         (uid,)).fetchone()
        quiz = c.execute("SELECT COUNT(*) n, AVG(score*100.0/total) avg FROM quiz_results WHERE user_id=?", (uid,)).fetchone()
        due = c.execute("SELECT COUNT(*) FROM cards WHERE user_id=? AND due_at<=?", (uid, time.time())).fetchone()[0]
        times = c.execute("SELECT created_at FROM sessions WHERE user_id=? AND status='done' "
                          "UNION ALL SELECT created_at FROM quiz_results WHERE user_id=?", (uid, uid)).fetchall()
    days = {datetime.fromtimestamp(t[0], TZ).date() for t in times}
    day = datetime.now(TZ).date()
    if day not in days:
        day -= timedelta(days=1)  # today is not over yet, so the streak still stands
    streak = 0
    while day in days:
        streak, day = streak + 1, day - timedelta(days=1)
    return {"lessons": done["n"], "credits_spent": db.credits(done["spent"]), "quizzes": quiz["n"],
            "quiz_average": round(quiz["avg"]) if quiz["n"] else None, "cards_due": due, "streak": streak}
