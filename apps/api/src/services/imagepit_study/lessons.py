"""The lessons of a chapter and their sections, as the chapter reader names them.

Section ids must match ``splitLessonSections`` in the web app
(``DynamicCanva/lessonSections.ts``): they are the reader's link targets.
``src/tests/fixtures/imagepit_lesson_sections.json`` checks both.
"""
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Iterable
from typing import Any

from sqlalchemy import JSON, Integer, bindparam, column, text
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity, ActivitySubTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.imagepit_study import StudySection

# Lesson bodies can be large: PostgreSQL returns the heading nodes only.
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
    """Runs of anything but letters and numbers become one hyphen."""
    normalized = unicodedata.normalize("NFKC", title).lower()
    return "-".join("".join(
        char if unicodedata.category(char)[0] in "LN" else " " for char in normalized
    ).split())


def lesson_sections(blocks: Iterable[Any]) -> list[tuple[str, str]]:
    """``(section id, title)`` of every top-level H2, in reading order."""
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


async def chapter_sections(db: AsyncSession, chapter_ids: Collection[int]) -> dict[int, list[StudySection]]:
    """Published lessons per chapter, one item per section.

    Lessons shown in the chapter reader are split at their H2 headings. Other
    lessons, and reader lessons without an H2, count as one item. Headings are
    read from the original language of the lesson.
    """
    rows = (await db.execute(
        select(
            ChapterActivity.chapter_id, Activity.id, Activity.activity_uuid, Activity.name,
            Activity.activity_sub_type, col(Activity.extra_metadata)["reader_layout"].as_string(),
        )
        .join(Activity, col(Activity.id) == ChapterActivity.activity_id)
        .where(col(ChapterActivity.chapter_id).in_(chapter_ids), Activity.published == True)  # noqa: E712
        .order_by(ChapterActivity.chapter_id, ChapterActivity.order, Activity.id)
    )).all()
    blocks = await _blocks(db, [
        activity_id for _, activity_id, _, _, sub_type, layout in rows
        if sub_type == ActivitySubTypeEnum.SUBTYPE_DYNAMIC_PAGE and layout == "sections"
    ])
    result: dict[int, list[StudySection]] = defaultdict(list)
    for chapter_id, activity_id, activity_uuid, name, _, _ in rows:
        for section_id, title in lesson_sections(blocks[activity_id]) or [("", "")]:
            result[chapter_id].append(StudySection(
                activity_uuid=activity_uuid, section_id=section_id, activity_name=name, title=title,
            ))
    return result
