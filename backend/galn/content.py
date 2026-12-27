"""The shared catalog: ready courses for every field and level, and lessons written in advance.

A copy ships with the site. A newer copy is pulled from the project's GitHub repository every few hours, so new
courses reach every site and phone without installing anything.
"""
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

import httpx
from pydantic import BaseModel, Field, ValidationError

from . import config
from .teacher import Card, LEVELS, Question

log = logging.getLogger("galn")
BUNDLED = Path(os.environ.get("CONTENT_DIR", config.ROOT / "content"))
PULLED = config.DB_PATH.parent / "content"
ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class CatalogLesson(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=500)
    ready: bool = False


class CatalogCourse(BaseModel):
    id: str = Field(pattern=f"^{ID.pattern}$", max_length=80)
    field: str
    level: str
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=1200)
    prerequisites: list[str] = Field(max_length=8)
    outcomes: list[str] = Field(min_length=1, max_length=8)
    lessons: list[CatalogLesson] = Field(min_length=4, max_length=12)


class CatalogField(BaseModel):
    id: str
    name: str


class Catalog(BaseModel):
    version: int
    fields: list[CatalogField]
    courses: list[CatalogCourse]

    def check(self) -> "Catalog":
        fields, ids = {f.id for f in self.fields}, [c.id for c in self.courses]
        if len(set(ids)) != len(ids) or any(c.field not in fields or c.level not in LEVELS for c in self.courses):
            raise ValueError("the catalog has a repeated course, or an unknown field or level")
        return self


class ReadyLesson(BaseModel):
    content: str = Field(min_length=200, max_length=60000)
    questions: list[Question] = Field(min_length=5, max_length=5)
    cards: list[Card] = Field(min_length=4, max_length=8)


_lock = threading.Lock()
_catalog: Catalog | None = None


def _read(folder) -> Catalog | None:
    try:
        return Catalog.model_validate_json((folder / "index.json").read_text(encoding="utf-8")).check()
    except FileNotFoundError:
        return None
    except (ValueError, OSError) as e:
        log.error("ignoring the catalog in %s: %s", folder, e)
        return None


def catalog() -> Catalog:
    global _catalog
    with _lock:
        if _catalog is None:
            found = [c for c in (_read(BUNDLED), _read(PULLED)) if c]
            _catalog = max(found, key=lambda c: c.version) if found else Catalog(version=0, fields=[], courses=[])
        return _catalog


def course(course_id: str) -> CatalogCourse | None:
    return next((c for c in catalog().courses if c.id == course_id), None)


def _save(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(f".{time.time_ns()}.part")
    part.write_text(text, encoding="utf-8")
    part.replace(path)


def refresh() -> bool:
    """Pull a newer catalog. A broken or unreachable one changes nothing."""
    global _catalog
    if not config.CONTENT_URL:
        return False
    try:
        r = httpx.get(f"{config.CONTENT_URL}/index.json", timeout=20, follow_redirects=True)
        r.raise_for_status()
        new = Catalog.model_validate_json(r.text).check()
    except (httpx.HTTPError, ValueError) as e:
        log.warning("no catalog update: %s", str(e)[:200])
        return False
    if new.version <= catalog().version:
        return False
    _save(PULLED / "index.json", r.text)
    with _lock:
        _catalog = new
    log.info("catalog updated to %s: %s courses", new.version, len(new.courses))
    return True


def ready_lesson(course_id: str, number: int, title: str) -> ReadyLesson | None:
    """A lesson written in advance, or None if the teacher has to write it now."""
    c = course(course_id)
    if not c or number > len(c.lessons) or not c.lessons[number - 1].ready or c.lessons[number - 1].title != title:
        return None
    name = f"lessons/{c.id}/{number}.json"
    for folder in (PULLED, BUNDLED):
        try:
            return ReadyLesson.model_validate_json((folder / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except ValidationError as e:
            log.error("ignoring %s: %s", folder / name, e)
    if not config.CONTENT_URL:
        return None
    try:
        r = httpx.get(f"{config.CONTENT_URL}/{name}", timeout=20, follow_redirects=True)
        r.raise_for_status()
        lesson = ReadyLesson.model_validate_json(r.text)
    except (httpx.HTTPError, ValueError) as e:
        log.warning("could not get %s, the teacher will write it: %s", name, str(e)[:200])
        return None
    _save(PULLED / name, r.text)
    return lesson
