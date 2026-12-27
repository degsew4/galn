"""Grows the shared catalog: adds courses where a field and level have the fewest, and writes lessons in advance.

    ANTHROPIC_API_KEY=... python tools/grow_content.py --courses 2 --lessons 6     (Claude, with sources from the web)
    GEMINI_API_KEY=...    python tools/grow_content.py --courses 0 --lessons 10    (Gemini's free tier, without sources)

Every lesson gets a second, separate check. What it finds is corrected and checked again; a lesson that still fails is not published. Run by .github/workflows/content.yml.
"""
import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["UPDATES"] = "off"  # work on the files here, not on a pulled copy
from galn import content, teacher  # noqa: E402
import gemini  # noqa: E402

LEVELS = list(teacher.LEVELS)  # which levels this run may write
FOLDER = Path(os.environ.get("CONTENT_DIR", ROOT / "content"))


def save(cat: content.Catalog) -> None:
    cat.version = max(cat.version + 1, int(time.time()))
    cat.check()
    (FOLDER / "index.json").write_text(json.dumps(cat.model_dump(), ensure_ascii=False, indent=1), encoding="utf-8")


async def add_course(cat: content.Catalog) -> None:
    count = Counter((c.field, c.level) for c in cat.courses)
    field, level = min(((f.id, lv) for f in cat.fields for lv in LEVELS), key=lambda k: count[k])
    name = next(f.name for f in cat.fields if f.id == field)
    plan = await teacher.catalog_course(name, level, [c.title for c in cat.courses if c.field == field])
    if plan.title in {c.title for c in cat.courses}:
        raise teacher.TeacherError("the new course repeats an existing title")
    n = count[field, level] + 1
    while content_id(field, level, n) in {c.id for c in cat.courses}:
        n += 1
    cat.courses.append(content.CatalogCourse(id=content_id(field, level, n), field=field, level=level, **plan.model_dump()))
    save(cat)
    print(f"added course: {plan.title} ({field}, {level})")


def content_id(field: str, level: str, n: int) -> str:
    return f"{field}-{level}-{n}"


def missing(cat: content.Catalog) -> list[tuple]:
    """First lessons first, so that every course can be opened at once; then the second ones, and so on."""
    waiting = [(n, i, c) for i, c in enumerate(cat.courses) if c.level in LEVELS for n, u in enumerate(c.lessons, 1) if not u.ready]
    return [(c, n) for n, _, c in sorted(waiting, key=lambda w: w[:2])]


async def add_lesson(cat: content.Catalog, c: content.CatalogCourse, n: int) -> bool:
    unit, text = c.lessons[n - 1], ""
    context = teacher.lesson_context({}, c.model_dump(), n)
    async for piece in teacher.lesson("learn", unit.title, c.level, context):
        if isinstance(piece, tuple) and piece[0] == "final":
            text = piece[1]
    for round_ in range(3):  # as written, then up to two corrections
        practice = await teacher.practice({"content": text, "level": c.level})
        lesson = content.ReadyLesson(content=text, **practice.model_dump())
        check = await teacher.review(unit.title, c.level, lesson.model_dump_json())
        if check.ok:
            break
        print(f"problems in {c.id}/{n} {unit.title}: {'; '.join(check.problems)[:300]}")
        if round_ == 2:
            print(f"not published: {c.id}/{n}")
            return False
        text = await teacher.fix(unit.title, c.level, text, check.problems)
    path = FOLDER / "lessons" / c.id / f"{n}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lesson.model_dump(), ensure_ascii=False, indent=1), encoding="utf-8")
    unit.ready = True
    save(cat)
    print(f"added lesson: {c.id}/{n} {unit.title}")
    return True


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--courses", type=int, default=2)
    p.add_argument("--lessons", type=int, default=6)
    p.add_argument("--only", default="", help="write lessons for this course id only")
    a = p.parse_args()
    if not teacher.ready():
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            raise SystemExit("ANTHROPIC_API_KEY or GEMINI_API_KEY is missing")
        teacher.writer = gemini.write
        teacher.config.RESEARCH = False
        LEVELS[:] = ["beginner", "intermediate"]  # deeper material waits for Claude, which also checks sources
    cat = content.Catalog.model_validate_json((FOLDER / "index.json").read_text(encoding="utf-8")).check()
    tried = failed = 0
    jobs = [lambda: add_course(cat)] * a.courses + [lambda c=c, n=n: add_lesson(cat, c, n) for c, n in [w for w in missing(cat) if a.only in ("", w[0].id)][:a.lessons]]
    for job in jobs:
        tried += 1
        try:
            await job()
        except teacher.TeacherError as e:
            failed += 1
            print(f"skipped: {e}")
        except gemini.QuotaUsedUp:
            print("The free requests for today are used up. The next run goes on from here.")
            return 0
    return 1 if tried and failed == tried else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
