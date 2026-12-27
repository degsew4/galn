"""Admin only: totals, users, and manual credit changes."""
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import config, db, teacher
from .auth import admin_user

router = APIRouter(prefix="/api/admin", dependencies=[Depends(admin_user)])


class CreditIn(BaseModel):
    amount: float = Field(ge=-10000, le=10000)
    note: str = Field(min_length=1, max_length=200)


@router.get("/overview")
def overview():
    week = time.time() - 7 * 86400
    with db.connect() as c:
        one = lambda q, *a: c.execute(q, a).fetchone()[0]
        return {
            "users": one("SELECT COUNT(*) FROM users"),
            "users_week": one("SELECT COUNT(*) FROM users WHERE created_at>?", week),
            "lessons": one("SELECT COUNT(*) FROM sessions WHERE status='done'"),
            "lessons_week": one("SELECT COUNT(*) FROM sessions WHERE status='done' AND created_at>?", week),
            "failed_week": one("SELECT COUNT(*) FROM sessions WHERE status='failed' AND created_at>?", week),
            "income": one("SELECT COALESCE(SUM(amount),0) FROM payments WHERE credited=1") / 100,
            "income_week": one("SELECT COALESCE(SUM(amount),0) FROM payments WHERE credited=1 AND created_at>?", week) / 100,
            "courses": one("SELECT COUNT(*) FROM courses WHERE status='done'"),
            "courses_week": one("SELECT COUNT(*) FROM courses WHERE status='done' AND created_at>?", week),
            "today": one("SELECT COUNT(*) FROM usage WHERE at>?", time.time() - 86400), "today_limit": config.SITE_DAILY_LIMIT,
            "setup": {"teacher": teacher.ready(), "payments": not config.PAYMENTS or bool(config.STRIPE_SECRET_KEY),
                      "webhook": not config.PAYMENTS or bool(config.STRIPE_WEBHOOK_SECRET), "email": bool(config.SMTP_HOST)},
        }


@router.get("/users")
def users(q: str = ""):
    with db.connect() as c:
        rows = c.execute(
            "SELECT id, email, name, role, balance, created_at, (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id "
            "AND status='done') lessons FROM users u WHERE instr(email, ?) OR instr(name, ?) "
            "ORDER BY created_at DESC LIMIT 100", (q.strip().lower(), q.strip())).fetchall()
    return [{**dict(r), "balance": db.credits(r["balance"])} for r in rows]


@router.post("/users/{uid}/credits")
def change_credits(uid: str, body: CreditIn):
    amount = round(body.amount * 100)
    if not amount:
        raise HTTPException(400, "צריך להזין כמות שונה מאפס")
    with db.tx() as c:
        u = c.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "המשתמש לא נמצא")
        if u["balance"] + amount < 0:
            raise HTTPException(400, "אי אפשר להוריד יותר קרדיטים ממה שיש למשתמש")
        db.add_credits(c, uid, amount, "admin", note=body.note)
        return {"balance": db.credits(u["balance"] + amount)}
