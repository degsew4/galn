"""Password-reset email, crash recovery and safe settings, tested directly on the server code."""
import os
import subprocess
import sys
import time
from pathlib import Path

BACKEND = str(Path(__file__).resolve().parents[1] / "backend")
CODE = r'''
import re, time
from fastapi.testclient import TestClient
from galn import auth, config, db
from galn.main import app
mails = []
class SMTP:
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def ehlo(self): pass
    def has_extn(self, x): return False
    def send_message(self, m): mails.append(m)
auth.smtplib.SMTP = SMTP
config.SMTP_HOST, config.SMTP_FROM = "x", "galn@galn.test"
with TestClient(app) as c:
    u = c.post("/api/auth/register", json={"name": "a", "email": "a@galn.test", "password": "secret123"}).json()
    assert c.post("/api/auth/forgot", json={"email": "nobody@galn.test"}).json() == {"ok": True} and not mails
    c.post("/api/auth/forgot", json={"email": "a@galn.test"})
    token = re.search(r"#/reset/(\S+)", mails[0].get_content()).group(1)
    assert c.post("/api/auth/reset", json={"token": token, "password": "newsecret1"}).status_code == 200
    assert c.post("/api/auth/reset", json={"token": token, "password": "newsecret2"}).status_code == 400
    assert c.post("/api/auth/login", json={"email": "a@galn.test", "password": "newsecret1"}).status_code == 200
    with db.tx() as t:
        t.execute("INSERT INTO sessions(id,user_id,action,topic,level,price,status,created_at) VALUES('s',?,'learn','t','beginner',500,'pending',?)", (u["id"], time.time() - 1000))
        db.add_credits(t, u["id"], -500, "learn", "s")
    db.sweep(); db.sweep()
    assert c.get("/api/auth/me").json()["balance"] == 20
'''


def run(code, tmp_path, **env):
    full = {**os.environ, "PYTHONPATH": BACKEND, "DB_PATH": str(tmp_path / "t.db"), **env}
    return subprocess.run([sys.executable, "-c", code], env=full, capture_output=True, text=True, timeout=60)


def test_reset_mail_works_once_and_crashed_lesson_is_refunded_once(tmp_path):
    r = run(CODE, tmp_path)
    assert r.returncode == 0, r.stderr


def test_production_refuses_unsafe_settings(tmp_path):
    r = run("from galn import config; config.check()", tmp_path, APP_ENV="production")
    assert r.returncode != 0
    assert "ADMIN_PASSWORD" in r.stderr and "https" in r.stderr
