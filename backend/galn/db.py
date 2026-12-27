"""SQLite storage. Money is kept as whole hundredths of a credit, never as floats."""
import sqlite3
import time
import uuid
from contextlib import contextmanager

from fastapi import HTTPException

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL, password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user', balance INTEGER NOT NULL DEFAULT 0 CHECK(balance >= 0),
  created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS logins(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS attempts(key TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_key ON attempts(key, at);
CREATE TABLE IF NOT EXISTS resets(
  token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  amount INTEGER NOT NULL, kind TEXT NOT NULL, ref TEXT, note TEXT, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ledger_user ON ledger(user_id, id);
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  action TEXT NOT NULL, topic TEXT NOT NULL, level TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',
  price INTEGER NOT NULL, status TEXT NOT NULL, share_id TEXT UNIQUE, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id, created_at);
CREATE INDEX IF NOT EXISTS sessions_time ON sessions(created_at);
CREATE TABLE IF NOT EXISTS messages(
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  question TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '', price INTEGER NOT NULL,
  status TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id, created_at);
CREATE TABLE IF NOT EXISTS questions(
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, pos INTEGER NOT NULL,
  prompt TEXT NOT NULL, options TEXT NOT NULL, correct INTEGER NOT NULL, explanation TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS questions_session ON questions(session_id);
CREATE TABLE IF NOT EXISTS quiz_results(
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL, score INTEGER NOT NULL, total INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS quiz_user ON quiz_results(user_id);
CREATE TABLE IF NOT EXISTS cards(
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL, front TEXT NOT NULL, back TEXT NOT NULL,
  interval_days REAL NOT NULL DEFAULT 0, ease REAL NOT NULL DEFAULT 2.5, due_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS cards_due ON cards(user_id, due_at);
CREATE TABLE IF NOT EXISTS payments(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, package_id TEXT NOT NULL,
  amount INTEGER NOT NULL, currency TEXT NOT NULL, credits INTEGER NOT NULL,
  payment_status TEXT NOT NULL, credited INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS usage(user_id TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS usage_at ON usage(at);
CREATE TABLE IF NOT EXISTS courses(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  topic TEXT NOT NULL, level TEXT NOT NULL, plan TEXT, status TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS courses_user ON courses(user_id, created_at);
CREATE TABLE IF NOT EXISTS exams(
  id TEXT PRIMARY KEY, course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE, user_id TEXT NOT NULL,
  questions TEXT, answers TEXT, result TEXT, score INTEGER, status TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS exams_course ON exams(course_id);
CREATE TABLE IF NOT EXISTS practice_locks(session_id TEXT PRIMARY KEY, at REAL NOT NULL);
"""


def init() -> None:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        # Databases made by the first version get the course columns; nothing in them is lost.
        if "course_id" not in {r["name"] for r in c.execute("PRAGMA table_info(sessions)")}:
            c.execute("ALTER TABLE sessions ADD COLUMN course_id TEXT REFERENCES courses(id) ON DELETE CASCADE")
            c.execute("ALTER TABLE sessions ADD COLUMN lesson_no INTEGER")
        if "catalog_id" not in {r["name"] for r in c.execute("PRAGMA table_info(courses)")}:
            c.execute("ALTER TABLE courses ADD COLUMN catalog_id TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_catalog_course ON courses(user_id, catalog_id) WHERE catalog_id IS NOT NULL")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_lesson_each ON sessions(course_id, lesson_no) "
                  "WHERE course_id IS NOT NULL AND status != 'failed'")


@contextmanager
def connect():
    c = sqlite3.connect(config.DB_PATH, timeout=15, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA synchronous=NORMAL")
    try:
        yield c
    finally:
        c.close()


@contextmanager
def tx():
    """A write transaction: everything inside is saved together, or not at all."""
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        c.execute("COMMIT")


def new_id() -> str:
    return uuid.uuid4().hex


def credits(units: int) -> float:
    return round(units / 100, 2)


def add_credits(c, user_id: str, amount: int, kind: str, ref: str = "", note: str = "") -> None:
    """Change a balance and log it. Refuses to go below zero."""
    if not amount:
        return
    done = c.execute("UPDATE users SET balance = balance + ? WHERE id = ? AND balance + ? >= 0",
                     (amount, user_id, amount)).rowcount
    if not done:
        raise HTTPException(402, "אין מספיק קרדיטים. טענו קרדיטים כדי להמשיך.")
    c.execute("INSERT INTO ledger(user_id, amount, kind, ref, note, created_at) VALUES(?,?,?,?,?,?)",
              (user_id, amount, kind, ref, note, time.time()))


def refund_unfinished(table: str, row_id: str) -> None:
    """Return the credits of work that failed. The status check makes a second refund impossible."""
    assert table in ("sessions", "messages")
    with tx() as c:
        if table == "sessions":
            row = c.execute("SELECT user_id, price FROM sessions WHERE id=?", (row_id,)).fetchone()
        else:
            row = c.execute("SELECT s.user_id, m.price FROM messages m JOIN sessions s ON s.id=m.session_id "
                            "WHERE m.id=?", (row_id,)).fetchone()
        if c.execute(f"UPDATE {table} SET status='failed' WHERE id=? AND status='pending'", (row_id,)).rowcount:
            add_credits(c, row["user_id"], row["price"], "refund", row_id)


def sweep() -> None:
    """Refund work cut off by a crash, and drop expired rows."""
    now = time.time()
    with connect() as c:
        stale = [(t, r["id"]) for t in ("sessions", "messages")
                 for r in c.execute(f"SELECT id FROM {t} WHERE status='pending' AND created_at < ?", (now - 900,))]
        c.execute("DELETE FROM attempts WHERE at < ?", (now - 7200,))
        c.execute("DELETE FROM logins WHERE expires_at < ?", (now,))
        c.execute("DELETE FROM resets WHERE expires_at < ?", (now,))
        c.execute("DELETE FROM practice_locks WHERE at < ?", (now - 300,))
        c.execute("DELETE FROM usage WHERE at < ?", (now - 90000,))
        c.execute("UPDATE courses SET status='failed' WHERE status='pending' AND created_at < ?", (now - 900,))
        c.execute("UPDATE exams SET status='failed' WHERE status='pending' AND created_at < ?", (now - 900,))
        c.execute("UPDATE exams SET status='ready' WHERE status='grading' AND created_at < ?", (now - 900,))
    for table, row_id in stale:
        refund_unfinished(table, row_id)
