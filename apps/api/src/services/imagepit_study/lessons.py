from collections import defaultdict
from collections.abc import Collection

from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.imagepit_study import StudySection
from src.services.imagepit_learning.lessons import (
    _blocks as _blocks, chapter_lessons, lesson_sections as lesson_sections,
)
from src.services.imagepit_learning.models import Section


async def chapter_sections(db: AsyncSession, chapter_ids: Collection[int]) -> dict[int, list[StudySection]]:
    # 課題も旧画面では1件として扱う。
    result = defaultdict(list)
    for chapter_id, lessons in (await chapter_lessons(db, chapter_ids)).items():
        for lesson in lessons:
            for item in lesson.sections or [Section(section_id="", title="")]:
                result[chapter_id].append(StudySection(
                    activity_uuid=lesson.activity_uuid, activity_name=lesson.name,
                    section_id=item.section_id, title=item.title,
                ))
    return result
