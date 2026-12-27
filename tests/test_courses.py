"""The free site: courses, sources, exams and daily limits."""
import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
API = os.environ["FREE_URL"] + "/api"


def user():
    s = requests.Session()
    assert s.post(f"{API}/auth/register", json={"name": "בדיקה", "email": f"{uuid.uuid4().hex}@galn.test", "password": "secret123"}).ok
    return s


def wait(s, path, statuses):
    for _ in range(80):
        r = s.get(f"{API}{path}").json()
        if r["status"] in statuses:
            return r
        time.sleep(0.1)
    raise AssertionError(r)


def test_payments_are_off_and_lessons_are_free():
    s = user()
    assert s.get(f"{API}/pricing").json()["payments"] is False
    assert s.get(f"{API}/packages").status_code == 404
    assert s.post(f"{API}/payments/checkout", json={}).status_code in (404, 405)
    before = s.get(f"{API}/auth/me").json()["balance"]
    assert s.post(f"{API}/learn", json={"topic": "x"}).json()["revenue"] == 0
    assert s.get(f"{API}/auth/me").json()["balance"] == before


def test_whole_course():
    s, other = user(), user()
    cid = s.post(f"{API}/courses", json={"topic": "סטטיסטיקה", "level": "university"}).json()["id"]
    course = wait(s, f"/courses/{cid}", ("done",))
    assert len(course["lessons"]) == 5
    assert s.post(f"{API}/courses/{cid}/exam").status_code == 400  # not before the lessons
    assert other.get(f"{API}/courses/{cid}").status_code == 404
    assert other.post(f"{API}/courses/{cid}/lessons/1/stream").status_code == 404

    with ThreadPoolExecutor(3) as ex:  # a double click writes one lesson
        codes = [r.status_code for r in ex.map(lambda _: s.post(f"{API}/courses/{cid}/lessons/1/stream"), range(3))]
    assert sorted(codes) == [200, 409, 409]
    for n in range(2, 6):
        r = s.post(f"{API}/courses/{cid}/lessons/{n}/stream").content.decode()
        assert "event: status" in r and "event: done" in r
    assert s.post(f"{API}/courses/{cid}/lessons/6/stream").status_code == 404
    lesson = s.get(f"{API}/sessions/{s.get(f'{API}/courses/{cid}').json()['lessons'][0]['session_id']}").json()
    assert "[&#91;1&#93;](https://stats.example.edu/book_%28v1%29)" in lesson["content"]
    assert "[^" not in lesson["content"] and "## מקורות" in lesson["content"]  # source 9 does not exist, so it was dropped
    assert s.get(f"{API}/sessions").json() == []  # course lessons live in the course

    eid = s.post(f"{API}/courses/{cid}/exam").json()["id"]
    assert s.post(f"{API}/courses/{cid}/exam").json()["id"] == eid
    exam = wait(s, f"/exams/{eid}", ("ready",))
    assert "correct" not in str(exam) and "SECRET_ANSWER" not in str(exam) and "rubric" not in str(exam)
    assert other.get(f"{API}/exams/{eid}").status_code == 404
    body = {"choices": [0, 0, 0, 0, 1, -1], "open": ["הוכחה", "  "]}
    assert other.post(f"{API}/exams/{eid}/submit", json=body).status_code == 404
    assert s.post(f"{API}/exams/{eid}/submit", json=body).ok
    assert s.post(f"{API}/exams/{eid}/submit", json=body).status_code == 409
    done = wait(s, f"/exams/{eid}", ("graded",))
    assert done["score"] == 40 + 17 + 0  # an empty answer gets nothing, whatever the AI said
    assert "לא נכתבה תשובה" in done["grades"][1]["feedback"]
    assert "SECRET_ANSWER" in done["open"][0]["model_answer"]
    assert s.get(f"{API}/courses").json()[0]["best_exam"] == 57
    assert s.delete(f"{API}/courses/{cid}").ok
    assert s.get(f"{API}/exams/{eid}").status_code == 404


def test_daily_limit():
    s = user()
    with ThreadPoolExecutor(5) as ex:
        codes = list(ex.map(lambda i: s.post(f"{API}/share", json={"topic": f"t{i}"}).status_code, range(20)))
    assert codes.count(200) == 15 and codes.count(429) == 5
    assert s.get(f"{API}/sessions").ok  # reading still works


def test_formulas_survive_json():
    from galn.teacher import Card, parse
    want = r"\(\frac{\theta}{2}\neq\nu\) \beta"
    assert parse(Card, '{"front":"%s","back":"a\\nb \\"q\\""}' % want).front == want  # single backslashes
    card = parse(Card, '{"front":"%s","back":"a\\nb \\"q\\""}' % want.replace("\\", "\\\\"))  # correct ones
    assert card.front == want and card.back == 'a\nb "q"'
