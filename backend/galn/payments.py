"""Stripe checkout. Credits are added once per payment, only after Stripe confirms the money arrived."""
import hashlib
import hmac
import json
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import config, db
from .auth import current_user

router = APIRouter(prefix="/api")
CURRENCY = "ils"
PACKAGES = {  # amount in agorot, credits in hundredths
    "starter": {"name": "התחלה", "amount": 2500, "credits": 2500},
    "popular": {"name": "קבוע", "amount": 5000, "credits": 6000},
    "pro": {"name": "מעמיק", "amount": 10000, "credits": 14000},
}


class CheckoutIn(BaseModel):
    package_id: str = Field(max_length=40)
    origin_url: str = Field(max_length=300)


@router.get("/packages")
def packages():
    return [{"id": k, "name": p["name"], "amount": p["amount"] / 100, "currency": CURRENCY,
             "credits": db.credits(p["credits"])} for k, p in PACKAGES.items()]


async def stripe(method: str, path: str, data: dict | None = None, key: str = "") -> dict:
    if not config.STRIPE_SECRET_KEY:
        raise HTTPException(503, "התשלומים עוד לא הוגדרו באתר (חסר STRIPE_SECRET_KEY).")
    headers = {"Authorization": f"Bearer {config.STRIPE_SECRET_KEY}"}
    if key:
        headers["Idempotency-Key"] = key
    try:
        async with httpx.AsyncClient(base_url=config.STRIPE_API_BASE, timeout=20) as h:
            r = await h.request(method, path, data=data, headers=headers)
            r.raise_for_status()
            return r.json()
    except httpx.HTTPError as e:
        raise HTTPException(502, "לא הצלחנו להגיע לשירות התשלומים. לא בוצע חיוב, נסו שוב.") from e


@router.post("/payments/checkout")
async def checkout(body: CheckoutIn, request: Request, user: dict = Depends(current_user)):
    p = PACKAGES.get(body.package_id)
    if not p:
        raise HTTPException(400, "החבילה לא קיימת")
    # Only our own address is accepted, so a payment can never return the user to a foreign site.
    if config.origin_of(body.origin_url) != config.PUBLIC_URL:
        raise HTTPException(400, "כתובת החזרה לא מוכרת. בדקו את PUBLIC_URL בהגדרות השרת.")
    s = await stripe("POST", "/v1/checkout/sessions", {
        "mode": "payment", "locale": "he", "customer_email": user["email"], "client_reference_id": user["id"],
        "line_items[0][quantity]": 1,
        "line_items[0][price_data][currency]": CURRENCY,
        "line_items[0][price_data][unit_amount]": p["amount"],
        "line_items[0][price_data][product_data][name]": f"GALN - {db.credits(p['credits']):g} קרדיטים",
        "success_url": f"{config.PUBLIC_URL}/?payment={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{config.PUBLIC_URL}/#/credits",
    }, key=db.new_id())
    with db.tx() as c:
        c.execute("INSERT INTO payments VALUES(?,?,?,?,?,?,'initiated',0,?)",
                  (s["id"], user["id"], body.package_id, p["amount"], CURRENCY, p["credits"], time.time()))
    return {"url": s["url"], "session_id": s["id"]}


def apply_payment(s: dict) -> None:
    with db.tx() as c:
        pay = c.execute("SELECT * FROM payments WHERE id=?", (s["id"],)).fetchone()
        if not pay or pay["credited"]:
            return
        status = "expired" if s.get("status") == "expired" else s.get("payment_status", "unpaid")
        c.execute("UPDATE payments SET payment_status=? WHERE id=?", (status, s["id"]))
        if status == "paid" and s.get("amount_total") == pay["amount"] and s.get("currency") == pay["currency"]:
            c.execute("UPDATE payments SET credited=1 WHERE id=?", (s["id"],))
            db.add_credits(c, pay["user_id"], pay["credits"], "purchase", s["id"], PACKAGES[pay["package_id"]]["name"])


@router.get("/payments/status/{payment_id}")
async def payment_status(payment_id: str, user: dict = Depends(current_user)):
    def load():
        with db.connect() as c:
            return c.execute("SELECT * FROM payments WHERE id=? AND user_id=?", (payment_id, user["id"])).fetchone()

    pay = load()
    if not pay:
        raise HTTPException(404, "התשלום לא נמצא")
    if not pay["credited"]:
        apply_payment(await stripe("GET", f"/v1/checkout/sessions/{pay['id']}"))
        pay = load()
    return {"session_id": pay["id"], "payment_status": pay["payment_status"], "credited": bool(pay["credited"]),
            "credits": db.credits(pay["credits"]), "amount": pay["amount"] / 100}


@router.post("/webhook/stripe")
async def webhook(request: Request):
    if not config.STRIPE_WEBHOOK_SECRET:
        raise HTTPException(503, "webhook not configured")
    payload = await request.body()
    parts = [x.split("=", 1) for x in request.headers.get("stripe-signature", "").split(",") if "=" in x]
    stamp = next((v for k, v in parts if k.strip() == "t"), "")
    expected = hmac.new(config.STRIPE_WEBHOOK_SECRET.encode(), stamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    fresh = stamp.isdigit() and abs(time.time() - int(stamp)) < 300
    if not fresh or not any(k.strip() == "v1" and hmac.compare_digest(v.encode(), expected.encode()) for k, v in parts):
        raise HTTPException(400, "bad signature")
    event = json.loads(payload)
    if event.get("type", "").startswith("checkout.session."):
        apply_payment(event["data"]["object"])
    return {"received": True}


@router.get("/ledger")
def ledger(user: dict = Depends(current_user)):
    with db.connect() as c:
        rows = c.execute("SELECT id, amount, kind, note, created_at FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT 100",
                         (user["id"],)).fetchall()
    return [{**dict(r), "amount": db.credits(r["amount"])} for r in rows]
