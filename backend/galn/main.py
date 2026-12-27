"""GALN server: API plus the website, in one process."""
import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import admin, auth, config, content, courses, db, lessons, payments

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("galn")
for noisy in ("httpx", "httpx2"):
    logging.getLogger(noisy).setLevel(logging.WARNING)


async def sweeper():
    pulled = 0.0
    while True:
        try:
            await asyncio.to_thread(db.sweep)
            if time.monotonic() - pulled > 6 * 3600 or not pulled:
                pulled = time.monotonic()
                await asyncio.to_thread(content.refresh)
        except Exception:
            log.exception("sweep failed")
        await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(_: FastAPI):
    config.check()
    db.init()
    auth.seed_admin()
    task = asyncio.create_task(sweeper())
    yield
    task.cancel()


app = FastAPI(title="GALN", lifespan=lifespan, docs_url=None if config.PRODUCTION else "/api/docs",
              redoc_url=None, openapi_url=None if config.PRODUCTION else "/api/openapi.json")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


@app.middleware("http")
async def guard(request: Request, call_next):
    origin = request.headers.get("origin")
    if (request.method not in ("GET", "HEAD", "OPTIONS") and origin
            and config.origin_of(origin) not in (config.PUBLIC_URL, config.origin_of(str(request.base_url)))):
        return JSONResponse({"detail": "הבקשה הגיעה מאתר אחר"}, 403)
    if int(request.headers.get("content-length") or 0) > 1_000_000:
        return JSONResponse({"detail": "הבקשה גדולה מדי"}, 413)
    r = await call_next(request)
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    if request.url.path.startswith("/api/"):
        r.headers.setdefault("Cache-Control", "no-store")
    else:
        r.headers["Content-Security-Policy"] = CSP
        r.headers["Cache-Control"] = ("public, max-age=604800" if request.url.path.startswith(("/fonts/", "/vendor/"))
                                      else "no-cache")
    if config.PRODUCTION:
        r.headers["Strict-Transport-Security"] = "max-age=31536000"
    return r


@app.exception_handler(RequestValidationError)
async def invalid(_: Request, e: RequestValidationError):
    fields = ", ".join(str(x["loc"][-1]) for x in e.errors())
    return JSONResponse({"detail": f"יש לתקן את הפרטים שנשלחו: {fields}"}, 422)


@app.get("/api/health")
def health():
    with db.connect() as c:
        busy = c.execute("SELECT (SELECT COUNT(*) FROM sessions WHERE status='pending') + (SELECT COUNT(*) FROM messages WHERE status='pending') "
                         "+ (SELECT COUNT(*) FROM courses WHERE status='pending') + (SELECT COUNT(*) FROM exams WHERE status IN ('pending','grading')) "
                         "+ (SELECT COUNT(*) FROM practice_locks)").fetchone()[0]
    return {"ok": True, "version": config.VERSION, "busy": busy}  # start.py waits for busy = 0 before it updates


if config.PAYMENTS:
    app.include_router(payments.router)
# Courses come first: lessons has a general /api/{action}/stream address.
for r in (auth.router, admin.router, courses.router, lessons.router):
    app.include_router(r)
app.mount("/", StaticFiles(directory=config.ROOT / "frontend", html=True), name="site")
