"""Accounts: registration, login, logout, password reset, and the current-user check."""
import hashlib
import re
import secrets
import smtplib
import sqlite3
import time
from email.message import EmailMessage

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import config, db

router = APIRouter(prefix="/api/auth")
hasher = PasswordHasher()
DUMMY_HASH = hasher.hash("no such user")
COOKIE = "access_token"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
WINDOW = 900


class Register(BaseModel):
    name: str = Field(max_length=80)
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class Login(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class Forgot(BaseModel):
    email: str = Field(max_length=200)


class Reset(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=200)


class ChangePassword(BaseModel):
    current: str = Field(max_length=200)
    password: str = Field(max_length=200)


def public_user(u) -> dict:
    return {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"],
            "balance": db.credits(u["balance"])}


def check_password_rules(password: str) -> None:
    if len(password) < 8:
        raise HTTPException(400, "הסיסמה צריכה להכיל לפחות 8 תווים")


def verify(password_hash: str, password: str) -> bool:
    try:
        return hasher.verify(password_hash, password)
    except (Argon2Error, InvalidHashError):
        return False


def client_ip(request: Request) -> str:
    # Behind a proxy, uvicorn fills this from X-Forwarded-For (see FORWARDED_ALLOW_IPS in the README).
    return request.client.host if request.client else "?"


def too_many(c, key: str, limit: int, window: int) -> bool:
    n = c.execute("SELECT COUNT(*) FROM attempts WHERE key=? AND at>?", (key, time.time() - window)).fetchone()[0]
    return n >= limit


def note_attempt(c, key: str) -> None:
    c.execute("INSERT INTO attempts VALUES(?,?)", (key, time.time()))


def start_login(c, response: Response, user_id: str) -> None:
    login_id, expires = db.new_id(), time.time() + config.SESSION_DAYS * 86400
    c.execute("INSERT INTO logins VALUES(?,?,?)", (login_id, user_id, expires))
    token = jwt.encode({"sub": user_id, "sid": login_id, "exp": int(expires)}, config.JWT_SECRET, "HS256")
    response.set_cookie(COOKIE, token, max_age=config.SESSION_DAYS * 86400, httponly=True,
                        secure=config.PRODUCTION, samesite="lax", path="/")


def login_id_from(request: Request) -> str | None:
    try:
        return jwt.decode(request.cookies.get(COOKIE, ""), config.JWT_SECRET, ["HS256"])["sid"]
    except (jwt.PyJWTError, KeyError):
        return None


def current_user(request: Request) -> dict:
    sid = login_id_from(request)
    if sid:
        with db.connect() as c:
            u = c.execute("SELECT u.* FROM logins l JOIN users u ON u.id=l.user_id WHERE l.id=? AND l.expires_at>?",
                          (sid, time.time())).fetchone()
        if u:
            return dict(u)
    raise HTTPException(401, "צריך להתחבר כדי להמשיך")


def admin_user(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "העמוד הזה פתוח למנהלים בלבד")
    return user


def seed_admin() -> None:
    if not config.ADMIN_EMAIL:
        return
    with db.tx() as c:
        if c.execute("SELECT 1 FROM users WHERE email=?", (config.ADMIN_EMAIL,)).fetchone():
            return
        uid = db.new_id()
        c.execute("INSERT INTO users VALUES(?,?,?,?,'admin',0,?)",
                  (uid, config.ADMIN_EMAIL, "מנהל", hasher.hash(config.ADMIN_PASSWORD), time.time()))
        db.add_credits(c, uid, 100000, "bonus", note="יתרת פתיחה למנהל")


@router.post("/register")
def register(body: Register, request: Request, response: Response):
    email, name = body.email.strip().lower(), body.name.strip()
    if not name:
        raise HTTPException(400, "צריך למלא שם")
    if not EMAIL_RE.match(email):
        raise HTTPException(400, "כתובת האימייל לא תקינה")
    check_password_rules(body.password)
    key = f"reg:{client_ip(request)}"
    with db.connect() as c:
        if too_many(c, key, config.REGISTER_LIMIT_PER_HOUR, 3600):
            raise HTTPException(429, "נפתחו יותר מדי חשבונות מהרשת הזו. נסו שוב בעוד שעה.")
    password_hash = hasher.hash(body.password)
    uid = db.new_id()
    try:
        with db.tx() as c:
            c.execute("INSERT INTO users VALUES(?,?,?,?,'user',0,?)", (uid, email, name, password_hash, time.time()))
            db.add_credits(c, uid, config.SIGNUP_BONUS, "bonus", note="מתנת הצטרפות")
            note_attempt(c, key)
            start_login(c, response, uid)
            user = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    except sqlite3.IntegrityError:
        raise HTTPException(400, "כבר קיים חשבון עם כתובת האימייל הזו")
    return public_user(user)


@router.post("/login")
def login(body: Login, request: Request, response: Response):
    email, ip = body.email.strip().lower(), client_ip(request)
    # Three counters: the email one still works when a proxy makes the address change between requests.
    limits = [(f"ip+email:{ip}:{email}", 5), (f"email:{email}", 10), (f"ip:{ip}", 50)]
    with db.connect() as c:
        if any(too_many(c, k, n, WINDOW) for k, n in limits):
            raise HTTPException(429, "יותר מדי ניסיונות התחברות. נסו שוב בעוד רבע שעה.")
        user = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    # Always verify something, so response time does not reveal which emails exist.
    if not verify(user["password_hash"] if user else DUMMY_HASH, body.password) or not user:
        with db.tx() as c:
            for k, _ in limits:
                note_attempt(c, k)
        raise HTTPException(401, "האימייל או הסיסמה לא נכונים")
    with db.tx() as c:
        c.execute("DELETE FROM attempts WHERE key IN (?,?)", (limits[0][0], limits[1][0]))
        start_login(c, response, user["id"])
    return public_user(user)


@router.post("/logout")
def logout(request: Request, response: Response):
    sid = login_id_from(request)
    if sid:
        with db.tx() as c:
            c.execute("DELETE FROM logins WHERE id=?", (sid,))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return public_user(user)


@router.post("/password")
def change_password(body: ChangePassword, response: Response, user: dict = Depends(current_user)):
    key = f"pw:{user['id']}"
    with db.connect() as c:
        if too_many(c, key, 5, WINDOW):
            raise HTTPException(429, "יותר מדי ניסיונות. נסו שוב בעוד רבע שעה.")
    if not verify(user["password_hash"], body.current):
        with db.tx() as c:
            note_attempt(c, key)
        raise HTTPException(400, "הסיסמה הנוכחית לא נכונה")
    check_password_rules(body.password)
    set_password(user["id"], body.password, response)
    return {"ok": True}


def set_password(user_id: str, password: str, response: Response) -> None:
    password_hash = hasher.hash(password)
    with db.tx() as c:
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash, user_id))
        c.execute("DELETE FROM logins WHERE user_id=?", (user_id,))  # sign out every device
        c.execute("DELETE FROM resets WHERE user_id=?", (user_id,))
        start_login(c, response, user_id)


def send_reset_mail(to: str, link: str) -> None:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "איפוס סיסמה ב-GALN", config.SMTP_FROM, to
    m.set_content(f"לבחירת סיסמה חדשה:\n{link}\n\nהקישור תקף לשעה. אם לא ביקשתם לאפס סיסמה, אפשר להתעלם מההודעה.")
    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as s:
        s.ehlo()
        if s.has_extn("starttls") or config.SMTP_USER:
            s.starttls()
        if config.SMTP_USER:
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
        s.send_message(m)


@router.post("/forgot")
def forgot(body: Forgot, request: Request, tasks: BackgroundTasks):
    if not config.SMTP_HOST:
        raise HTTPException(503, "שליחת אימייל עוד לא הוגדרה באתר. פנו למנהל האתר.")
    email = body.email.strip().lower()
    keys = [(f"forgot:{email}", 3), (f"forgot-ip:{client_ip(request)}", 20)]
    with db.tx() as c:
        if any(too_many(c, k, n, 3600) for k, n in keys):
            raise HTTPException(429, "נשלחו יותר מדי בקשות. נסו שוב בעוד שעה.")
        for k, _ in keys:
            note_attempt(c, k)
        user = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if user:
            token = secrets.token_urlsafe(32)
            c.execute("INSERT INTO resets VALUES(?,?,?)",
                      (hashlib.sha256(token.encode()).hexdigest(), user["id"], time.time() + 3600))
            tasks.add_task(send_reset_mail, email, f"{config.PUBLIC_URL}/#/reset/{token}")
    return {"ok": True}  # same answer either way, so it does not reveal who has an account


@router.post("/reset")
def reset(body: Reset, response: Response):
    check_password_rules(body.password)
    with db.connect() as c:
        row = c.execute("SELECT user_id FROM resets WHERE token_hash=? AND expires_at>?",
                        (hashlib.sha256(body.token.encode()).hexdigest(), time.time())).fetchone()
    if not row:
        raise HTTPException(400, "הקישור לא תקף או שפג תוקפו. בקשו קישור חדש.")
    set_password(row["user_id"], body.password, response)
    return {"ok": True}
