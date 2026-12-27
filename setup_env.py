"""Creates .env with a strong random secret and admin password. Run once: python setup_env.py"""
import secrets
from pathlib import Path

root = Path(__file__).resolve().parent
target = root / ".env"
if target.exists():
    raise SystemExit(".env already exists; nothing was changed.")
password = secrets.token_urlsafe(15)
text = (root / ".env.example").read_text(encoding="utf-8")
text = text.replace("JWT_SECRET=", f"JWT_SECRET={secrets.token_urlsafe(48)}", 1)
text = text.replace("ADMIN_PASSWORD=", f"ADMIN_PASSWORD={password}", 1)
target.write_text(text, encoding="utf-8")
target.chmod(0o600)
print("Created .env\nThe admin email and password are inside it.\nNext: put your ANTHROPIC_API_KEY in .env")
