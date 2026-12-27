"""Full courses: a syllabus, lessons that build on each other, and a graded final exam."""
import asyncio
import json
import logging
import sqlite3
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import content, db, teacher
from .auth import current_user
from .lessons import Level, begin, own_session, require_teacher, save_practice, session_out, spawn, sse, stream_response, use

router = APIRouter(prefix="/api")
log = logging.getLogger("galn")


class CourseIn(BaseModel):
    topic: str = Field(min_length=1, max_length=300)
    level: Level = "university"


class ExamIn(BaseModel):
    choices: list[int] = Field(min_length=6, max_length=6)
    open: list[str] = Field(min_length=2, max_length=2)


def own(table: Literal["courses", "exams"], row_id: str, user_id: str) -> dict:
    with db.connect() as c:
        row = c.execute(f"SELECT * FROM {table} WHERE id=? AND user_id=?", (row_id, user_id)).fetchone()
    if not row:
        raise HTTPException(404, "הקורס לא נמצא" if table == "courses" else "המבחן לא נמצא")
    return dict(row)


def ready_course(course_id: str, user_id: str) -> tuple[dict, dict]:
    course = own("courses", course_id, user_id)
    if course["status"] != "done":
        raise HTTPException(409, "תוכנית הקורס עוד לא מוכנה")
    return course, json.loads(course["plan"])


async def job(table: str, row_id: str, failed: str, work) -> None:
    """Run background work and record the result, or the failure, on its row."""
    status = failed
    try:
        fields = await work
        with db.tx() as c:
            sets = ", ".join(f"{k}=?" for k in fields)
            c.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*fields.values(), row_id))
        status = None
    except teacher.TeacherError as e:
        log.error("teacher failed on %s %s: %s", table, row_id, e)
    except Exception:
        log.exception("job failed on %s %s", table, row_id)
    finally:
        if status:
            with db.tx() as c:
                c.execute(f"UPDATE {table} SET status=? WHERE id=?", (status, row_id))


# ---------- the shared catalog ----------

@router.get("/catalog")
def catalog():
    c = content.catalog()
    return {"fields": [f.model_dump() for f in c.fields], "courses": [
        {"id": x.id, "field": x.field, "level": x.level, "title": x.title, "description": x.description,
         "lessons": len(x.lessons), "ready": sum(u.ready for u in x.lessons)} for x in c.courses]}


@router.get("/catalog/{course_id}")
def catalog_course(course_id: str):
    c = content.course(course_id)
    if not c:
        raise HTTPException(404, "הקורס לא נמצא בקטלוג")
    return c


@router.post("/catalog/{course_id}/start")
def start_catalog_course(course_id: str, user: dict = Depends(current_user)):
    """The plan is already written, so this costs nothing and needs no waiting."""
    x = content.course(course_id)
    if not x:
        raise HTTPException(404, "הקורס לא נמצא בקטלוג")
    plan = x.model_dump(include={"title", "description", "prerequisites", "outcomes"})
    plan["lessons"] = [{"title": u.title, "goal": u.goal} for u in x.lessons]
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO courses(id,user_id,topic,level,plan,status,created_at,catalog_id) VALUES(?,?,?,?,?,'done',?,?)",
                  (db.new_id(), user["id"], x.title, x.level, json.dumps(plan, ensure_ascii=False), time.time(), x.id))
        return {"id": c.execute("SELECT id FROM courses WHERE user_id=? AND catalog_id=?", (user["id"], x.id)).fetchone()[0]}


# ---------- courses ----------

async def write_plan(topic: str, level: str) -> dict:
    return {"plan": (await teacher.syllabus(topic, level)).model_dump_json(), "status": "done"}


@router.post("/courses")
async def create_course(body: CourseIn, user: dict = Depends(current_user)):
    require_teacher()
    topic, cid = " ".join(body.topic.split()), db.new_id()
    if not topic:
        raise HTTPException(400, "צריך לכתוב נושא")
    with db.tx() as c:
        use(c, user)
        c.execute("INSERT INTO courses(id,user_id,topic,level,status,created_at) VALUES(?,?,?,?,'pending',?)",
                  (cid, user["id"], topic, body.level, time.time()))
    spawn(job("courses", cid, "failed", write_plan(topic, body.level)))
    return {"id": cid, "status": "pending"}


@router.get("/courses")
def list_courses(user: dict = Depends(current_user)):
    with db.connect() as c:
        rows = c.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM sessions s WHERE s.course_id=c.id AND s.status='done') done, "
            "(SELECT MAX(score) FROM exams e WHERE e.course_id=c.id AND e.status='graded') best FROM courses c "
            "WHERE user_id=? AND status!='failed' ORDER BY created_at DESC LIMIT 100", (user["id"],)).fetchall()
    out = []
    for r in rows:
        plan = json.loads(r["plan"]) if r["plan"] else None
        out.append({"id": r["id"], "topic": r["topic"], "level": r["level"], "status": r["status"], "done": r["done"],
                    "title": plan["title"] if plan else r["topic"], "lessons": len(plan["lessons"]) if plan else 0,
                    "best_exam": r["best"], "created_at": r["created_at"]})
    return out


@router.get("/courses/{cid}")
def get_course(cid: str, user: dict = Depends(current_user)):
    course = own("courses", cid, user["id"])
    out = {k: course[k] for k in ("id", "topic", "level", "status", "created_at")}
    if course["status"] != "done":
        return out
    plan = json.loads(course["plan"])
    with db.connect() as c:
        made = {r["lesson_no"]: r for r in c.execute(
            "SELECT id, lesson_no, status, (SELECT MAX(score*100/total) FROM quiz_results q WHERE q.session_id=s.id) best "
            "FROM sessions s WHERE course_id=? AND status!='failed'", (cid,))}
        exams = c.execute("SELECT id, status, score, created_at FROM exams WHERE course_id=? AND status!='failed' "
                          "ORDER BY created_at DESC", (cid,)).fetchall()
    for i, u in enumerate(plan["lessons"], 1):
        s = made.get(i)
        x = content.course(course["catalog_id"]) if course["catalog_id"] else None
        u["ready"] = bool(x and i <= len(x.lessons) and x.lessons[i - 1].ready and x.lessons[i - 1].title == u["title"])
        u.update(session_id=s["id"] if s else None, status=s["status"] if s else None, best_score=s["best"] if s else None)
    return {**out, **plan, "exams": [dict(e) for e in exams]}


@router.delete("/courses/{cid}")
def delete_course(cid: str, user: dict = Depends(current_user)):
    course = own("courses", cid, user["id"])
    with db.tx() as c:
        busy = c.execute("SELECT 1 FROM sessions WHERE course_id=? AND status='pending' UNION ALL "
                         "SELECT 1 FROM exams WHERE course_id=? AND status IN ('pending','grading')", (cid, cid)).fetchone()
        if busy or course["status"] == "pending":
            raise HTTPException(409, "המורה עוד עובד על הקורס הזה. נסו שוב בעוד רגע.")
        c.execute("DELETE FROM courses WHERE id=?", (cid,))
    return {"ok": True}


def open_ready(user: dict, course: dict, number: int, title: str, ready: content.ReadyLesson) -> StreamingResponse:
    """A lesson from the catalog: no waiting, no AI cost, and its quiz is already there."""
    sid = db.new_id()
    try:
        with db.tx() as c:
            c.execute("INSERT INTO sessions(id,user_id,action,topic,level,content,price,status,created_at,course_id,lesson_no) "
                      "VALUES(?,?,'learn',?,?,?,0,'done',?,?,?)",
                      (sid, user["id"], title, course["level"], ready.content, time.time(), course["id"], number))
            save_practice(c, sid, user["id"], ready)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "השיעור הזה כבר נפתח. רעננו את עמוד הקורס.")
    return StreamingResponse(iter([sse("start", {"id": sid}), sse("done", {**session_out(own_session(user["id"], sid)), "practice": True})]),
                             media_type="text/event-stream")


@router.post("/courses/{cid}/lessons/{number}/stream")
async def course_lesson(cid: str, number: int, user: dict = Depends(current_user)):
    course, plan = ready_course(cid, user["id"])
    if not 1 <= number <= len(plan["lessons"]):
        raise HTTPException(404, "השיעור לא נמצא")
    title = plan["lessons"][number - 1]["title"]
    if course["catalog_id"]:
        ready = await asyncio.to_thread(content.ready_lesson, course["catalog_id"], number, title)
        if ready:
            return open_ready(user, course, number, title, ready)
    try:
        sid = begin(user, "learn", title, course["level"], course=(cid, number))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "השיעור הזה כבר נכתב. רעננו את עמוד הקורס.")
    return stream_response("sessions", sid,
                           teacher.lesson("learn", title, course["level"], teacher.lesson_context(course, plan, number)),
                           lambda: session_out(own_session(user["id"], sid)))


# ---------- final exam: 6 choice questions of 10 points, 2 open questions of 20 ----------

async def write_exam(plan: dict, level: str, texts: list[str]) -> dict:
    return {"questions": (await teacher.exam(plan, level, texts)).model_dump_json(), "status": "ready"}


@router.post("/courses/{cid}/exam")
async def create_exam(cid: str, user: dict = Depends(current_user)):
    require_teacher()
    course, plan = ready_course(cid, user["id"])
    eid = db.new_id()
    with db.tx() as c:
        open_exam = c.execute("SELECT id FROM exams WHERE course_id=? AND status IN ('pending','ready','grading')", (cid,)).fetchone()
        if open_exam:
            return {"id": open_exam["id"]}
        texts = [r["content"] for r in c.execute(
            "SELECT content FROM sessions WHERE course_id=? AND status='done' ORDER BY lesson_no", (cid,))]
        if len(texts) < len(plan["lessons"]):
            raise HTTPException(400, "המבחן נפתח אחרי שלומדים את כל השיעורים בקורס")
        use(c, user)
        c.execute("INSERT INTO exams(id,course_id,user_id,status,created_at) VALUES(?,?,?,'pending',?)",
                  (eid, cid, user["id"], time.time()))
    spawn(job("exams", eid, "failed", write_exam(plan, course["level"], texts)))
    return {"id": eid}


@router.get("/exams/{eid}")
def get_exam(eid: str, user: dict = Depends(current_user)):
    e = own("exams", eid, user["id"])
    course = own("courses", e["course_id"], user["id"])
    out = {"id": eid, "course_id": e["course_id"], "status": e["status"], "score": e["score"],
           "title": json.loads(course["plan"])["title"]}
    if not e["questions"]:
        return out
    q = json.loads(e["questions"])
    out["answers"] = json.loads(e["answers"]) if e["answers"] else None
    if e["status"] == "graded":
        return {**out, **q, "grades": json.loads(e["result"])["grades"]}
    # Until grading, the page gets the questions only: no answers and no grading guide.
    return {**out, "multiple": [{"prompt": m["prompt"], "options": m["options"]} for m in q["multiple"]],
            "open": [{"prompt": o["prompt"]} for o in q["open"]]}


async def grade_exam(q: dict, choices: list[int], texts: list[str], level: str) -> dict:
    grading = await teacher.grade(q["open"], texts, level)
    points = [0 if not t.strip() else g.points for g, t in zip(grading.grades, texts)]
    grades = [{"points": p, "feedback": g.feedback if t.strip() else "לא נכתבה תשובה, ולכן אין מה לבדוק."}
              for p, g, t in zip(points, grading.grades, texts)]
    score = sum(10 for a, m in zip(choices, q["multiple"]) if a == m["correct"]) + sum(points)
    return {"result": json.dumps({"grades": grades}, ensure_ascii=False), "score": score, "status": "graded"}


@router.post("/exams/{eid}/submit")
async def submit_exam(eid: str, body: ExamIn, user: dict = Depends(current_user)):
    require_teacher()
    if any(len(t) > 8000 for t in body.open):
        raise HTTPException(400, "תשובה פתוחה יכולה להכיל עד 8,000 תווים")
    e = own("exams", eid, user["id"])
    level = own("courses", e["course_id"], user["id"])["level"]
    with db.tx() as c:
        use(c, user)
        if not c.execute("UPDATE exams SET status='grading', answers=?, created_at=? WHERE id=? AND status='ready'",
                         (json.dumps(body.model_dump(), ensure_ascii=False), time.time(), eid)).rowcount:
            raise HTTPException(409, "המבחן הזה כבר הוגש")
    # If grading fails the exam goes back to 'ready' with the answers kept, so nothing has to be typed again.
    spawn(job("exams", eid, "ready", grade_exam(json.loads(e["questions"]), body.choices, body.open, level)))
    return {"status": "grading"}
