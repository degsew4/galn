"""Money, isolation and failure tests that the original file did not cover."""
import hashlib
import hmac
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

API = os.environ["REACT_APP_BACKEND_URL"] + "/api"
SITE = os.environ["REACT_APP_BACKEND_URL"]
FAKE = os.environ["STRIPE_API_BASE"]


def user():
    s = requests.Session()
    r = s.post(f"{API}/auth/register", json={"name": "בדיקה", "email": f"{uuid.uuid4().hex}@galn.test", "password": "secret123"})
    assert r.status_code == 200, r.text
    s.email = r.json()["email"]
    return s


def balance(s):
    return s.get(f"{API}/auth/me").json()["balance"]


def admin():
    s = requests.Session()
    assert s.post(f"{API}/auth/login", json={"email": "admin@galn.app", "password": "admin123"}).ok
    return s


def buy(s, package="starter"):
    r = s.post(f"{API}/payments/checkout", json={"package_id": package, "origin_url": SITE})
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


def hook(sid, secret="whsec_test", at=None, **over):
    obj = {**requests.get(f"{FAKE}/v1/checkout/sessions/{sid}").json(), **over}
    body = json.dumps({"type": "checkout.session.completed", "data": {"object": obj}}).encode()
    t = str(int(at or time.time()))
    sig = hmac.new(secret.encode(), t.encode() + b"." + body, hashlib.sha256).hexdigest()
    return requests.post(f"{API}/webhook/stripe", data=body, headers={"Stripe-Signature": f"t={t},v1={sig}"})


def lesson(s, topic="פוטוסינתזה"):
    r = s.post(f"{API}/learn", json={"topic": topic, "level": "beginner"})
    assert r.status_code == 200, r.text
    return r.json()


# ---- payments ----

def test_paid_checkout_is_credited_once_even_in_parallel():
    s = user()
    sid = buy(s)
    requests.post(f"{FAKE}/test/pay/{sid}")
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda i: hook(sid) if i % 2 else s.get(f"{API}/payments/status/{sid}"), range(16)))
    assert s.get(f"{API}/payments/status/{sid}").json()["credited"] is True
    assert balance(s) == 45


def test_webhook_rejects_bad_or_old_signature():
    s = user()
    sid = buy(s)
    assert hook(sid, secret="wrong", payment_status="paid").status_code == 400
    assert hook(sid, at=time.time() - 3600, payment_status="paid").status_code == 400
    assert balance(s) == 20


def test_wrong_amount_is_not_credited():
    s = user()
    sid = buy(s)
    requests.post(f"{FAKE}/test/pay/{sid}", data={"amount": 1})
    assert s.get(f"{API}/payments/status/{sid}").json()["credited"] is False
    assert balance(s) == 20


def test_payment_is_private_and_returns_only_to_our_site():
    sid = buy(user())
    assert user().get(f"{API}/payments/status/{sid}").status_code == 404
    r = user().post(f"{API}/payments/checkout", json={"package_id": "starter", "origin_url": "https://evil.example"})
    assert r.status_code == 400


# ---- credits ----

@pytest.mark.parametrize("topic", ["FAIL_NOW", "CUT_MIDWAY"])
def test_failed_lesson_is_refunded(topic):
    s = user()
    assert s.post(f"{API}/learn", json={"topic": topic, "level": "beginner"}).status_code == 502
    assert balance(s) == 20
    assert s.get(f"{API}/sessions").json() == []


def test_parallel_requests_cannot_overspend():
    s = user()
    with ThreadPoolExecutor(8) as ex:
        codes = list(ex.map(lambda i: s.post(f"{API}/price", json={"topic": f"t{i}"}).status_code, range(8)))
    assert codes.count(200) == 2 and codes.count(402) == 6
    assert balance(s) >= 0


def test_never_charged_more_than_the_shown_price():
    s = user()
    assert s.post(f"{API}/learn", json={"topic": "x", "max_price": 1}).status_code == 409
    assert balance(s) == 20


def test_ledger_adds_up_to_balance():
    s = user()
    lesson(s)
    s.post(f"{API}/share", json={"topic": "FAIL_NOW"})
    assert round(sum(x["amount"] for x in s.get(f"{API}/ledger").json()), 2) == balance(s)


# ---- lessons ----

def test_stream_and_closing_the_tab_keeps_the_lesson():
    s = user()
    with s.post(f"{API}/learn/stream", json={"topic": "SLOW"}, stream=True) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        next(r.iter_content(200))
    for _ in range(50):
        got = s.get(f"{API}/sessions").json()
        if got and got[0]["status"] == "done":
            break
        time.sleep(0.2)
    assert len(s.get(f"{API}/sessions/{got[0]['id']}").json()["content"]) > 300


def test_ask_quiz_and_cards():
    s = user()
    sid = lesson(s)["id"]
    before = balance(s)
    r = s.post(f"{API}/sessions/{sid}/ask/stream", json={"question": "למה?"})
    assert "event: done" in r.content.decode()
    assert balance(s) == before - 0.5
    p = s.post(f"{API}/sessions/{sid}/practice")
    assert p.status_code == 200, p.text
    assert "correct" not in p.text and len(p.json()["questions"]) == 5
    assert balance(s) == before - 0.5
    g = s.post(f"{API}/sessions/{sid}/quiz", json={"answers": [0, 0, 0, 1, -1]}).json()
    assert g["score"] == 3
    cards = s.get(f"{API}/cards/due").json()["cards"]
    assert len(cards) == 6
    c = cards[0]["id"]
    assert s.post(f"{API}/cards/{c}/review", json={"grade": "good"}).json()["interval_days"] == 1
    assert len(s.get(f"{API}/cards/due").json()["cards"]) == 5
    assert user().post(f"{API}/cards/{c}/review", json={"grade": "good"}).status_code == 404
    st = s.get(f"{API}/stats").json()
    assert (st["lessons"], st["streak"], st["quiz_average"], st["cards_due"]) == (1, 1, 60, 5)
    assert s.delete(f"{API}/sessions/{sid}").ok
    assert s.get(f"{API}/cards/due").json()["cards"] == []


def test_lesson_is_private_and_sharing_can_stop():
    s, other = user(), user()
    sid = lesson(s)["id"]
    for r in (other.get(f"{API}/sessions/{sid}"), other.delete(f"{API}/sessions/{sid}"),
              other.post(f"{API}/sessions/{sid}/practice"),
              other.post(f"{API}/sessions/{sid}/ask/stream", json={"question": "x"})):
        assert r.status_code == 404
    share = s.post(f"{API}/sessions/{sid}/share-link").json()["share_id"]
    pub = requests.get(f"{API}/shared/{share}")
    assert pub.ok and s.email not in pub.text and "user_id" not in pub.text
    s.delete(f"{API}/sessions/{sid}/share-link")
    assert requests.get(f"{API}/shared/{share}").status_code == 404


# ---- accounts ----

def test_logout_kills_a_copied_cookie():
    s = user()
    stolen = s.cookies["access_token"]
    s.post(f"{API}/auth/logout")
    assert requests.get(f"{API}/auth/me", cookies={"access_token": stolen}).status_code == 401


def test_cookie_flags():
    r = requests.post(f"{API}/auth/register", json={"name": "x", "email": f"{uuid.uuid4().hex}@galn.test", "password": "secret123"})
    flags = r.headers["set-cookie"].lower()
    assert "httponly" in flags and "samesite=lax" in flags


def test_lockout_after_five():
    s = user()
    codes = [requests.post(f"{API}/auth/login", json={"email": s.email, "password": "bad"}).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_password_change_signs_out_other_devices():
    s, other = user(), requests.Session()
    other.post(f"{API}/auth/login", json={"email": s.email, "password": "secret123"})
    assert s.post(f"{API}/auth/password", json={"current": "wrong", "password": "newsecret1"}).status_code == 400
    assert s.post(f"{API}/auth/password", json={"current": "secret123", "password": "newsecret1"}).ok
    assert s.get(f"{API}/auth/me").ok and other.get(f"{API}/auth/me").status_code == 401


def test_other_sites_cannot_post():
    r = user().post(f"{API}/learn", json={"topic": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_admin_only():
    s = user()
    assert s.get(f"{API}/admin/users").status_code == 403
    a = admin()
    uid = s.get(f"{API}/auth/me").json()["id"]
    assert a.post(f"{API}/admin/users/{uid}/credits", json={"amount": 7.5, "note": "בדיקה"}).json()["balance"] == 27.5
    assert a.post(f"{API}/admin/users/{uid}/credits", json={"amount": -100, "note": "בדיקה"}).status_code == 400
    assert a.get(f"{API}/admin/overview").json()["users"] > 1
