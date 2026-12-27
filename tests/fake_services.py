"""Local stand-ins for the AI and Stripe, for tests only. The app never uses these by itself."""
import json
import re
import uuid

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, StreamingResponse
import asyncio

app = FastAPI()
paid: dict[str, dict] = {}
LESSON = """בשיעור הזה נבין **איך צמח מייצר לעצמו אוכל** מאור, מים ואוויר. (טקסט בדיקה)

## מה נכנס ומה יוצא

הצמח קולט פחמן דו־חמצני מהאוויר ומים מהקרקע. בעזרת אנרגיית האור הוא בונה מהם סוכר, ופולט חמצן.

| נכנס | יוצא |
|---|---|
| מים | סוכר |
| פחמן דו־חמצני | חמצן |

## דוגמה פתורה

נניח עציץ בארון חשוך במשך שבוע. אין אור, ולכן אין ייצור סוכר. הצמח משתמש במה שאגר, והעלים מצהיבים.

> טעות נפוצה: "הצמח אוכל אדמה". האדמה מספקת מים ומינרלים, אבל רוב המסה של הצמח מגיעה מהאוויר.

## מה לקחת מכאן

- האור הוא מקור האנרגיה, לא חומר בניין
- החמצן הוא תוצר לוואי
- `6CO₂ + 6H₂O → C₆H₁₂O₆ + 6O₂`
"""
PRACTICE = json.dumps({"questions": [
    {"prompt": f"שאלה {i + 1}: מאיפה מגיעה רוב המסה של הצמח?", "options": ["מהאוויר", "מהאדמה", "מהאור", "מהשורשים"],
     "correct": 0, "explanation": "הפחמן שבונה את הצמח מגיע מהפחמן הדו־חמצני שבאוויר."} for i in range(5)],
    "cards": [{"front": f"מושג {i + 1}", "back": "הסבר קצר"} for i in range(6)]}, ensure_ascii=False)


MC = [{"prompt": f"שאלה {i + 1}: מהו \\(x^2\\) כאשר \\(x=2\\)?", "options": ["4", "2", "8", "16"], "correct": 0, "explanation": "כי \\(2^2=4\\)."} for i in range(6)]
PLAN = json.dumps({"title": "מבוא לסטטיסטיקה", "description": "קורס בדיקה על הסקה מנתונים.", "prerequisites": ["אלגברה תיכונית"],
                   "outcomes": ["לחשב ממוצע ושונות", "לפרש רווח סמך"], "lessons": [{"title": f"נושא {i + 1}: ממוצע ושונות", "goal": "לחשב ולפרש"} for i in range(5)]}, ensure_ascii=False)
EXAM = json.dumps({"multiple": MC, "open": [{"prompt": f"שאלה פתוחה {i + 1}: הוכיחו כי \\(\\bar{{x}}\\) חסר הטיה.", "rubric": ["הגדרה (10)", "הוכחה (10)"], "model_answer": "SECRET_ANSWER \\(E[\\bar{x}]=\\mu\\)"} for i in range(2)]}, ensure_ascii=False)
GRADES = json.dumps({"grades": [{"points": 17, "feedback": "ההוכחה נכונה, אבל חסר נימוק לליניאריות התוחלת."}, {"points": 12, "feedback": "ההגדרה טובה. החישוב לא הושלם."}]}, ensure_ascii=False)
UNI = r"""בשיעור הזה נגדיר תוחלת ונוכיח שהממוצע המדגמי חסר הטיה [^1]. (טקסט בדיקה)

## הגדרה

יהיו \(X_1,\dots,X_n\) משתנים מקריים עם תוחלת \(\mu\) [^2]. הממוצע המדגמי הוא:

$$\bar{X}=\frac{1}{n}\sum_{i=1}^{n}X_i$$

## הוכחה

מליניאריות התוחלת מתקבל [^9]:

$$E[\bar{X}]=\frac{1}{n}\sum_{i=1}^{n}E[X_i]=\mu$$

> טעות נפוצה: חוסר הטיה לא אומר שהאומדן קרוב לערך האמיתי בכל מדגם.
"""


def verdict(user):
    bad = "REJECT" in user or ("FIXABLE" in user and "(תוקן)" not in user)
    return {"ok": not bad, "problems": ["חישוב שגוי בדוגמה"] if bad else []}


@app.post("/v1/messages")
async def messages(request: Request):
    body = await request.json()
    user = body["messages"][-1]["content"]
    if "FAIL_NOW" in user:
        return JSONResponse({"type": "error", "error": {"type": "invalid_request_error", "message": "test"}}, 400)
    sy = body["system"]
    if body.get("tools"):
        return StreamingResponse(research(body), media_type="text/event-stream")
    if "עורך מדעי מצא" in sy:
        body["fixed"] = True
    text = json.dumps(verdict(user)) if '"problems":[' in sy else PLAN if '"lessons":[' in sy else EXAM if '"multiple":[' in sy else GRADES if '"grades":[' in sy else PRACTICE if '"questions"' in sy else UNI if "הרצאה אוניברסיטאית" in sy else ("תשובה קצרה: כן, כי האור מספק את האנרגיה." if "<lesson" in body["system"] else LESSON)

    if body.get('fixed'):
        text = user.split('\n\n', 1)[1].rsplit('\n\nהבעיות:', 1)[0] + '\n\n(תוקן)' + (' https://made-up.example' if 'LINK' in user else '')

    async def events():
        def ev(d):
            return f"event: {d['type']}\ndata: {json.dumps(d, ensure_ascii=False)}\n\n"
        yield ev({"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "content": [],
                  "model": body["model"], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}})
        yield ev({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
        parts = re.findall(r".{1,40}", text, re.S)
        for i, p in enumerate(parts):
            if "CUT_MIDWAY" in user and i == 3:
                yield ev({"type": "error", "error": {"type": "overloaded_error", "message": "test"}})
                return
            yield ev({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": p}})
            await asyncio.sleep(0.1 if "SLOW" in user else 0.01)
        yield ev({"type": "content_block_stop", "index": 0})
        yield ev({"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 9}})
        yield ev({"type": "message_stop"})
    return StreamingResponse(events(), media_type="text/event-stream")


async def research(body):
    def ev(d):
        return f"event: {d['type']}\ndata: {json.dumps(d, ensure_ascii=False)}\n\n"
    yield ev({"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "content": [], "model": body["model"],
              "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}})
    for i in range(2):
        yield ev({"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": "", "citations": []}})
        yield ev({"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": f"ממצא {i + 1}. "}})
        yield ev({"type": "content_block_delta", "index": i, "delta": {"type": "citations_delta", "citation": {
            "type": "web_search_result_location", "url": f"https://stats.example.edu/book_(v{i + 1})", "title": f"Statistics [open] textbook {i + 1}",
            "encrypted_index": "x", "cited_text": "The sample mean is unbiased."}}})
        yield ev({"type": "content_block_stop", "index": i})
    yield ev({"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 9}})
    yield ev({"type": "message_stop"})


@app.post("/v1beta/models/{call}")
async def gemini(call: str, request: Request):
    """The first model has no quota left, the second one is busy once and then works."""
    body = await request.json()
    if request.headers.get("x-goog-api-key") != "free-key":
        return JSONResponse({"error": {"code": 400, "message": "API key not valid"}}, 400)
    if call.startswith("first:") or request.query_params:
        return JSONResponse({"error": {"code": 429, "message": "quota", "details": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}}, 429)
    gemini.calls = getattr(gemini, "calls", 0) + 1
    if gemini.calls == 1:
        return JSONResponse({"error": {"code": 503, "message": "busy"}}, 503)
    sy, user = body["systemInstruction"]["parts"][0]["text"], body["contents"][-1]["parts"][0]["text"]
    text = json.dumps({"ok": True, "problems": []}) if '"problems":[' in sy else PRACTICE if '"questions"' in sy else LESSON
    if "CUT" in user:
        return {"candidates": [{"content": {"parts": [{"text": "חצי"}]}, "finishReason": "MAX_TOKENS"}]}
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": "מחשבה", "thought": True}, {"text": text}]}, "finishReason": "STOP"}]}


@app.post("/v1/checkout/sessions")
async def create(request: Request):
    f = await request.form()
    sid = "cs_test_" + uuid.uuid4().hex
    paid[sid] = {"id": sid, "object": "checkout.session", "status": "open", "payment_status": "unpaid",
                 "amount_total": int(f["line_items[0][price_data][unit_amount]"]), "currency": f["line_items[0][price_data][currency]"],
                 "url": f"https://checkout.stripe.com/c/pay/{sid}"}
    return paid[sid]


@app.get("/v1/checkout/sessions/{sid}")
def get(sid: str):
    return paid[sid]


@app.post("/test/pay/{sid}")
def pay(sid: str, amount: int | None = Form(None)):
    paid[sid].update(status="complete", payment_status="paid")
    if amount is not None:
        paid[sid]["amount_total"] = amount
    return paid[sid]
