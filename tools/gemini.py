"""Lets the content generator write with Google's free Gemini tier instead of Claude.

Only for writing the catalog in advance. It is not used as the live teacher in the site or the app: Google's terms
(https://ai.google.dev/gemini-api/terms) do not allow the API inside an app that people under 18 are likely to use, and
free requests may be read by Google. Nothing about the learners is ever sent here, only the course plans.
"""
import asyncio
import os
from typing import AsyncIterator

import httpx

from galn.teacher import TeacherError

BASE = os.environ.get("GEMINI_API_BASE", "https://generativelanguage.googleapis.com")
WAIT = float(os.environ.get("GEMINI_WAIT", "30"))
# Tried in this order. When the free daily quota of one is used up, the next one takes over.
models = os.environ.get("GEMINI_MODELS", "gemini-3.5-flash,gemini-3.1-flash-lite").split(",")


class QuotaUsedUp(Exception):
    """No free requests are left today. The next run goes on from here."""


async def write(system: str, messages: list[dict]) -> AsyncIterator[str]:
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]} for m in messages],
            "generationConfig": {"maxOutputTokens": 32000}}
    tries = 0
    async with httpx.AsyncClient(base_url=BASE, timeout=300, headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"].strip()}) as h:
        while models:
            try:
                r = await h.post(f"/v1beta/models/{models[0]}:generateContent", json=body)
            except httpx.HTTPError as e:
                r = None
                problem = type(e).__name__
            if r is not None:
                if r.status_code == 200:
                    yield text_of(r.json())
                    return
                problem = f"{r.status_code} {message(r)}"
                if r.status_code == 404 or (r.status_code == 429 and "PerDay" in r.text):
                    print(f"{models.pop(0)}: {'not available' if r.status_code == 404 else 'no free requests left today'}")
                    continue
                if r.status_code in (400, 401, 403):
                    raise SystemExit(f"::error::Gemini refused the request: {problem}")
            tries += 1
            if tries > 4:
                raise TeacherError(problem)
            await asyncio.sleep(WAIT * tries)  # a per-minute limit, or a busy service
    raise QuotaUsedUp


def message(r: httpx.Response) -> str:
    try:
        return r.json()["error"]["message"][:300]
    except (ValueError, KeyError, TypeError):
        return ""


def text_of(answer: dict) -> str:
    found = (answer.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in found.get("content", {}).get("parts", []) if not p.get("thought"))
    if found.get("finishReason") != "STOP" or not text.strip():
        raise TeacherError(f"stopped: {found.get('finishReason') or answer.get('promptFeedback')}")
    return text
