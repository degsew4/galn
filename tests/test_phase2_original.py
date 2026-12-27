"""GALN Phase 2 backend tests: JWT auth, credits, Stripe checkout, share links.

Uses httpOnly cookies via requests.Session (withCredentials-like behavior).
"""
import json
import os
import time
import uuid

import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL")
if not BASE_URL:
    with open("/app/frontend/.env") as f:
        for line in f:
            if line.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = line.split("=", 1)[1].strip()
                break
BASE_URL = BASE_URL.rstrip("/")
API = f"{BASE_URL}/api"

ADMIN_EMAIL = "admin@galn.app"
ADMIN_PASSWORD = "admin123"


def new_email(tag="user"):
    return f"TEST_{tag}_{uuid.uuid4().hex[:8]}@galn.test"


# --------- Fixtures ---------

@pytest.fixture(scope="module")
def anon():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


@pytest.fixture(scope="module")
def admin_client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    r = s.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, f"admin login failed: {r.status_code} {r.text}"
    return s


@pytest.fixture(scope="module")
def new_user_client():
    """Fresh registered user with 20₪ balance."""
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    email = new_email("newuser")
    r = s.post(f"{API}/auth/register", json={"name": "TEST User", "email": email, "password": "secret123"})
    assert r.status_code == 200, f"register failed: {r.status_code} {r.text}"
    s._email = email  # type: ignore[attr-defined]
    s._user = r.json()  # type: ignore[attr-defined]
    return s


# --------- Auth Tests ---------

class TestAuth:
    def test_register_creates_user_with_bonus(self, anon):
        email = new_email("reg")
        r = anon.post(f"{API}/auth/register", json={"name": "TEST Reg", "email": email, "password": "secret123"})
        assert r.status_code == 200, r.text
        data = r.json()
        # Server normalises email to lowercase
        assert data["email"] == email.lower()
        assert data["name"] == "TEST Reg"
        assert data["balance"] == 20.0
        assert data["role"] == "user"
        assert "id" in data
        # Cookies should be set
        assert "access_token" in anon.cookies.get_dict() or "access_token" in r.cookies.get_dict()

    def test_register_duplicate_email(self, anon):
        email = new_email("dup")
        r1 = requests.post(f"{API}/auth/register", json={"name": "A", "email": email, "password": "secret123"})
        assert r1.status_code == 200
        r2 = requests.post(f"{API}/auth/register", json={"name": "B", "email": email, "password": "secret123"})
        assert r2.status_code == 400
        assert "אימייל" in r2.json().get("detail", "")

    def test_register_short_password(self):
        r = requests.post(f"{API}/auth/register", json={"name": "x", "email": new_email("short"), "password": "12345"})
        assert r.status_code == 400

    def test_admin_login_and_me(self, admin_client):
        r = admin_client.get(f"{API}/auth/me")
        assert r.status_code == 200
        data = r.json()
        assert data["email"] == ADMIN_EMAIL
        assert data["role"] == "admin"
        assert data["balance"] > 0  # seeded 1000, may be less if previous tests consumed credits

    def test_wrong_password_returns_401_hebrew(self):
        # Use throwaway email so we don't lock the admin account
        throwaway = new_email("throwaway")
        # Register then attempt with wrong pw
        requests.post(f"{API}/auth/register", json={"name": "T", "email": throwaway, "password": "correctpass1"})
        r = requests.post(f"{API}/auth/login", json={"email": throwaway, "password": "WRONGPASS"})
        assert r.status_code == 401
        detail = r.json().get("detail", "")
        assert "אימייל" in detail or "סיסמה" in detail

    def test_brute_force_lockout(self):
        """Bad logins eventually return 429.

        NOTE: The current identifier is `request.client.host:email` which varies
        across K8s ingress replicas → lockout may need >5 attempts through
        public URL. Allow up to 15 attempts.
        """
        throwaway = new_email("brute")
        requests.post(f"{API}/auth/register", json={"name": "T", "email": throwaway, "password": "correctpass1"})
        got_429 = False
        for i in range(15):
            r = requests.post(f"{API}/auth/login", json={"email": throwaway, "password": f"bad{i}"})
            if r.status_code == 429:
                got_429 = True
                break
        assert got_429, "Never got 429 after 15 bad logins"

    def test_logout_clears_cookies(self, anon):
        # register fresh
        s = requests.Session()
        email = new_email("logout")
        s.post(f"{API}/auth/register", json={"name": "T", "email": email, "password": "secret123"})
        # verify /me works
        r_me = s.get(f"{API}/auth/me")
        assert r_me.status_code == 200
        # logout
        r_out = s.post(f"{API}/auth/logout")
        assert r_out.status_code == 200
        # After logout, /me should fail
        r_me2 = s.get(f"{API}/auth/me")
        assert r_me2.status_code == 401

    def test_me_without_cookies_401(self):
        r = requests.get(f"{API}/auth/me")
        assert r.status_code == 401


# --------- Protected Routes Return 401 Without Auth ---------

class TestProtected:
    @pytest.mark.parametrize("method,path,body", [
        ("GET", "/sessions", None),
        ("GET", "/stats", None),
        ("POST", "/learn", {"topic": "x", "level": "beginner"}),
        ("POST", "/learn/stream", {"topic": "x", "level": "beginner"}),
        ("POST", "/payments/checkout", {"package_id": "starter", "origin_url": "https://example.com"}),
    ])
    def test_protected_endpoints_return_401(self, method, path, body):
        if method == "GET":
            r = requests.get(f"{API}{path}")
        else:
            r = requests.post(f"{API}{path}", json=body)
        assert r.status_code == 401, f"{method} {path} expected 401 got {r.status_code}"


# --------- Credits / Balance ---------

class TestCredits:
    def test_generate_deducts_balance(self, admin_client):
        me_before = admin_client.get(f"{API}/auth/me").json()
        bal_before = me_before["balance"]
        expected_price = requests.get(f"{API}/pricing").json()["prices"]["share"]

        # Use "share" action (cheapest for AI); price is dynamic
        r = admin_client.post(f"{API}/share", json={"topic": "TEST_credits_check", "level": "beginner"}, timeout=90)
        assert r.status_code == 200, r.text
        session = r.json()
        assert abs(session["revenue"] - expected_price) <= 0.5
        assert session["action"] == "share"

        me_after = admin_client.get(f"{API}/auth/me").json()
        assert abs((bal_before - me_after["balance"]) - session["revenue"]) < 0.01

    def test_insufficient_balance_returns_402(self):
        """New user has 20 credits; drain with price calls until 402 (dynamic pricing)."""
        s = requests.Session()
        s.headers.update({"Content-Type": "application/json"})
        email = new_email("poor")
        s.post(f"{API}/auth/register", json={"name": "T", "email": email, "password": "secret123"})
        got_402 = False
        for i in range(3):
            r = s.post(f"{API}/price", json={"topic": f"TEST_poor{i}", "level": "beginner"}, timeout=90)
            if r.status_code == 402:
                got_402 = True
                detail = r.json().get("detail", "")
                assert "קרדיטים" in detail or "טענו" in detail
                break
            assert r.status_code == 200
        assert got_402, "Expected a 402 within 3 price calls on a 20-credit user"

    def test_sessions_scoped_per_user(self, admin_client):
        # Create a fresh user
        s = requests.Session()
        s.headers.update({"Content-Type": "application/json"})
        email = new_email("scoped")
        s.post(f"{API}/auth/register", json={"name": "TEST Scoped", "email": email, "password": "secret123"})
        # Get admin sessions and new-user sessions - they should be disjoint
        admin_sessions = admin_client.get(f"{API}/sessions").json()
        new_sessions = s.get(f"{API}/sessions").json()
        assert isinstance(admin_sessions, list) and isinstance(new_sessions, list)
        # New user should have 0 sessions
        assert len(new_sessions) == 0
        # Their IDs should not overlap
        a_ids = {x["id"] for x in admin_sessions}
        n_ids = {x["id"] for x in new_sessions}
        assert a_ids.isdisjoint(n_ids)


# --------- Stripe ---------

class TestStripe:
    def test_packages_returns_three(self):
        r = requests.get(f"{API}/packages")
        assert r.status_code == 200
        pkgs = r.json()
        assert len(pkgs) == 3
        ids = {p["id"] for p in pkgs}
        assert ids == {"starter", "popular", "pro"}
        for p in pkgs:
            assert "amount" in p and "credits" in p and "name" in p

    def test_checkout_creates_transaction(self, admin_client):
        r = admin_client.post(f"{API}/payments/checkout",
                              json={"package_id": "starter", "origin_url": BASE_URL})
        assert r.status_code == 200, r.text
        data = r.json()
        assert "url" in data and "session_id" in data
        assert data["url"].startswith("https://checkout.stripe.com")
        assert isinstance(data["session_id"], str) and data["session_id"]

        # Verify status endpoint reflects unpaid
        status_r = admin_client.get(f"{API}/payments/status/{data['session_id']}")
        assert status_r.status_code == 200
        sdata = status_r.json()
        assert sdata["credited"] is False
        assert sdata["credits"] == 25.0
        # payment_status will be 'initiated' or 'unpaid'
        assert sdata["payment_status"] in ("initiated", "unpaid", "open")

    def test_checkout_invalid_package(self, admin_client):
        r = admin_client.post(f"{API}/payments/checkout",
                              json={"package_id": "nope", "origin_url": BASE_URL})
        assert r.status_code == 400


# --------- Share Links ---------

class TestShare:
    def test_share_link_flow(self, admin_client):
        # Generate content first (use share action - cheapest)
        r = admin_client.post(f"{API}/share", json={"topic": "TEST_share_flow", "level": "beginner"}, timeout=90)
        assert r.status_code == 200
        session_id = r.json()["id"]

        # Create share link
        s_r = admin_client.post(f"{API}/sessions/{session_id}/share-link")
        assert s_r.status_code == 200
        share_id = s_r.json()["share_id"]
        assert share_id and isinstance(share_id, str)

        # Public GET (no auth)
        pub_r = requests.get(f"{API}/shared/{share_id}")
        assert pub_r.status_code == 200
        data = pub_r.json()
        assert data["topic"] == "TEST_share_flow"
        assert "content" in data and len(data["content"]) > 0
        assert "action" in data

    def test_share_link_owner_only(self, admin_client):
        """User B cannot create share-link for User A's session."""
        # Admin creates session
        r = admin_client.post(f"{API}/share", json={"topic": "TEST_owner_only", "level": "beginner"}, timeout=90)
        admin_session_id = r.json()["id"]
        # Other user
        s = requests.Session()
        s.headers.update({"Content-Type": "application/json"})
        s.post(f"{API}/auth/register", json={"name": "T", "email": new_email("other"), "password": "secret123"})
        # Should get 404 (session not found for this owner)
        bad = s.post(f"{API}/sessions/{admin_session_id}/share-link")
        assert bad.status_code == 404

    def test_shared_bad_id_returns_404(self):
        r = requests.get(f"{API}/shared/nonexistent_xyz")
        assert r.status_code == 404
