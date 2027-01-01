"""章リーダーと同じ順と識別子で小見出しを返す。"""
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Iterable
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import JSON, Integer, bindparam, column, text
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity, ActivitySubTypeEnum, ActivityTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.courses import Course
from src.db.trail_runs import TrailRun
from src.services.courses.activities.access import verify_activity_reader_access
from src.services.imagepit_learning import models as m
from src.services.imagepit_learning.people import require_org

# 本文は大きいため、PostgreSQLからは見出しだけをまとめて取る。
_POSTGRES_HEADINGS = text("""
    SELECT activity.id AS activity_id, block.node AS node
    FROM activity, json_array_elements(
        CASE WHEN json_typeof(activity.content -> 'content') = 'array'
        THEN activity.content -> 'content' ELSE '[]'::json END
    ) WITH ORDINALITY AS block(node, position)
    WHERE activity.id IN :ids
        AND activity.content ->> 'type' = 'doc'
        AND block.node ->> 'type' = 'heading'
    ORDER BY activity.id, block.position
""").bindparams(bindparam("ids", expanding=True)).columns(column("activity_id", Integer), column("node", JSON))


def _text(node: dict) -> str:
    value = node.get("text")
    return value if value is not None else "".join(_text(child) for child in node.get("content") or [])


def _slug(title: str) -> str:
    """英数字以外の連続をハイフンにする。"""
    normalized = unicodedata.normalize("NFKC", title).lower()
    return "-".join("".join(
        char if unicodedata.category(char)[0] in "LN" else " " for char in normalized
    ).split())


def lesson_sections(blocks: Iterable[Any]) -> list[tuple[str, str]]:
    """最上位のH2を表示順に返す。"""
    sections: list[tuple[str, str]] = []
    used: set[str] = set()
    for block in blocks:
        if block.get("type") != "heading" or (block.get("attrs") or {}).get("level") != 2:
            continue
        title = _text(block).strip()
        stem = section_id = f"section-{_slug(title) or 'untitled'}"
        duplicate = 2
        while section_id in used:
            section_id = f"{stem}-{duplicate}"
            duplicate += 1
        used.add(section_id)
        sections.append((section_id, title or str(len(sections) + 1)))
    return sections


async def _blocks(db: AsyncSession, activity_ids: list[int]) -> dict[int, list]:
    blocks: dict[int, list] = defaultdict(list)
    if not activity_ids:
        return blocks
    if db.get_bind().dialect.name == "postgresql":
        for activity_id, node in (await db.execute(_POSTGRES_HEADINGS, {"ids": activity_ids})).all():
            blocks[activity_id].append(node)
        return blocks
    query = select(Activity.id, Activity.content).where(col(Activity.id).in_(activity_ids))
    for activity_id, content in (await db.execute(query)).all():
        if content.get("type") == "doc":
            blocks[activity_id] = content.get("content") or []
    return blocks


async def chapter_lessons(db: AsyncSession, chapter_ids: Collection[int]) -> dict[int, list[m.Lesson]]:
    rows = (await db.execute(
        select(
            ChapterActivity.chapter_id, Activity.id, Activity.activity_uuid, Activity.name,
            Activity.activity_type, Activity.activity_sub_type, col(Activity.extra_metadata)["reader_layout"].as_string(),
        )
        .join(Activity, col(Activity.id) == ChapterActivity.activity_id)
        .join(Chapter, col(Chapter.id) == ChapterActivity.chapter_id)
        .where(Activity.org_id == Chapter.org_id, col(ChapterActivity.chapter_id).in_(chapter_ids), Activity.published == True)  # noqa: E712
        .order_by(ChapterActivity.chapter_id, ChapterActivity.order, Activity.id)
    )).all()
    blocks = await _blocks(db, [
        activity_id for _, activity_id, _, _, _, sub_type, layout in rows
        if sub_type == ActivitySubTypeEnum.SUBTYPE_DYNAMIC_PAGE and layout == "sections"
    ])
    result: dict[int, list[m.Lesson]] = defaultdict(list)
    for chapter_id, activity_id, activity_uuid, name, kind, _, _ in rows:
        headings = [] if kind == ActivityTypeEnum.TYPE_ASSIGNMENT else lesson_sections(blocks[activity_id]) or [("", "")]
        result[chapter_id].append(m.Lesson(
            activity_uuid=activity_uuid, name=name,
            sections=[m.Section(section_id=key, title=title) for key, title in headings],
        ))
    return result


async def reader(request: Request, db: AsyncSession, user, activity_uuid: str, *, check_org: bool = True) -> m.Reader:
    # 閲覧判定に必要な属性だけで、本文を持たない Activity を組み立てる。
    row = (await db.execute(
        select(Course, Chapter, Activity.id, Activity.name, Activity.activity_type,
               Activity.activity_sub_type, Activity.published, Activity.lock_type)
        .select_from(Activity)
        .join(Course, col(Course.id) == Activity.course_id)
        .join(ChapterActivity, col(ChapterActivity.activity_id) == Activity.id)
        .join(Chapter, col(Chapter.id) == ChapterActivity.chapter_id)
        .where(Activity.activity_uuid == activity_uuid, Activity.org_id == Course.org_id, Chapter.org_id == Course.org_id)
    )).first()
    if row is None:
        raise HTTPException(404, "Activity not found")
    course, chapter, activity_id, name, kind, subtype, published, lock = row
    if check_org:
        await require_org(db, user.id, course.org_id)
    enrolled = select(TrailRun.id).where(TrailRun.course_id == course.id, TrailRun.user_id == user.id)
    recordable = published and course.published and (await db.execute(enrolled)).first() is not None
    sections = []
    if recordable:
        activity = Activity(id=activity_id, name=name, activity_uuid=activity_uuid, org_id=course.org_id,
                            course_id=course.id, activity_type=kind, activity_sub_type=subtype,
                            published=published, lock_type=lock)
        await verify_activity_reader_access(request, activity, course, user, db, parent_chapter=chapter)
        lessons = (await chapter_lessons(db, [chapter.id]))[chapter.id]
        sections = next((item.sections for item in lessons if item.activity_uuid == activity_uuid), [])
    return m.Reader(org_id=course.org_id, recordable=recordable, name=name, chapter_name=chapter.name,
                    course_name=course.name, sections=sections)
