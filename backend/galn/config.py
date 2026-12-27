"""All settings come from environment variables (or the .env file in the project root)."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def origin_of(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower() if p.scheme in ("http", "https") and p.netloc else ""


PRODUCTION = _env("APP_ENV", "development") == "production"
PUBLIC_URL = origin_of(_env("PUBLIC_URL", "http://localhost:8000"))
DB_PATH = Path(_env("DB_PATH", str(ROOT / "data" / "galn.db")))
JWT_SECRET = _env("JWT_SECRET")

# repo.json names the GitHub repository that updates and new content come from.
REPO = json.loads((ROOT / "repo.json").read_text(encoding="utf-8"))["repo"]
UPDATES = _env("UPDATES", "on") == "on"
CONTENT_URL = _env("CONTENT_URL", f"https://raw.githubusercontent.com/{REPO}/main/content") if UPDATES else ""
VERSION = int((ROOT / "VERSION").read_text().strip())

ADMIN_EMAIL = _env("ADMIN_EMAIL").lower()
ADMIN_PASSWORD = _env("ADMIN_PASSWORD")

ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY")
AI_MODEL = _env("AI_MODEL", "claude-sonnet-5-6")

RESEARCH = _env("RESEARCH", "on") == "on"  # the teacher searches the web for sources before each lesson

# Credits and Stripe are off by default: the site is free, with daily limits that cap the AI bill.
PAYMENTS = _env("PAYMENTS_ENABLED", "false") == "true"
USER_DAILY_LIMIT = int(_env("USER_DAILY_LIMIT", "30"))
SITE_DAILY_LIMIT = int(_env("SITE_DAILY_LIMIT", "200"))
STRIPE_SECRET_KEY = _env("STRIPE_SECRET_KEY")
STRIPE_WEBHOOK_SECRET = _env("STRIPE_WEBHOOK_SECRET")
STRIPE_API_BASE = _env("STRIPE_API_BASE", "https://api.stripe.com")

SMTP_HOST = _env("SMTP_HOST")
SMTP_PORT = int(_env("SMTP_PORT", "587"))
SMTP_USER = _env("SMTP_USER")
SMTP_PASSWORD = _env("SMTP_PASSWORD")
SMTP_FROM = _env("SMTP_FROM", SMTP_USER)

REGISTER_LIMIT_PER_HOUR = int(_env("REGISTER_LIMIT_PER_HOUR", "10"))
SIGNUP_BONUS = 2000  # hundredths of a credit
SESSION_DAYS = 14


def check() -> None:
    """Refuse to start with settings that would be unsafe."""
    problems = []
    if len(JWT_SECRET) < 32:
        problems.append("JWT_SECRET must be at least 32 characters (run: python setup_env.py)")
    if bool(ADMIN_EMAIL) != bool(ADMIN_PASSWORD):
        problems.append("Set both ADMIN_EMAIL and ADMIN_PASSWORD, or neither")
    if PRODUCTION:
        if ADMIN_PASSWORD and len(ADMIN_PASSWORD) < 12:
            problems.append("ADMIN_PASSWORD must be at least 12 characters in production")
        if not PUBLIC_URL.startswith("https://"):
            problems.append("PUBLIC_URL must start with https:// in production")
        if PAYMENTS and STRIPE_SECRET_KEY and not STRIPE_WEBHOOK_SECRET:
            problems.append("STRIPE_WEBHOOK_SECRET is required with Stripe in production")
    if problems:
        raise SystemExit("GALN cannot start:\n - " + "\n - ".join(problems))
