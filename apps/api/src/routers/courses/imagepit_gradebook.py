"""コースの修了条件と、設定画面の選択肢。"""

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.assignments import Assignment
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CompletionPolicy, CompletionSelection
from src.db.users import PublicUser
from src.security.auth import get_current_user
from src.services.courses.imagepit_completion import get_policy, set_policy
from src.services.imagepit_learning.gradebook import course_chapters, require_grading
from src.services.imagepit_learning.models import Named

router = APIRouter()


class CompletionAssignment(BaseModel):
    assignment_uuid: str
    title: str
    chapter_id: int | None


class CompletionSettings(CompletionPolicy):
    chapters: list[Named]
    assignments: list[CompletionAssignment]


async def _settings(db: AsyncSession, course: Course, policy: CompletionPolicy) -> CompletionSettings:
    chapters, chapter_by_activity = await course_chapters(course, db)
    choices = set(policy.eligible_assignment_uuids) | set(policy.required_assignment_uuids)
    rows = (await db.exec(
        select(Assignment.assignment_uuid, Assignment.title, Assignment.activity_id, Assignment.chapter_id)
        .where(Assignment.course_id == course.id, Assignment.org_id == course.org_id,
               col(Assignment.assignment_uuid).in_(choices))
        .order_by(Assignment.id)
    )).all()
    return CompletionSettings(
        **policy.model_dump(),
        chapters=list(chapters.values()),
        assignments=[
            CompletionAssignment(
                assignment_uuid=uuid, title=title,
                chapter_id=chapter_by_activity.get(activity_id, chapter_id if chapter_id in chapters else None),
            )
            for uuid, title, activity_id, chapter_id in rows
        ],
    )


@router.get("/{course_uuid}/gradebook/completion")
async def read_completion_policy(
    request: Request,
    response: Response,
    course_uuid: str,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> CompletionSettings:
    course = await require_grading(request, course_uuid, current_user, db_session)
    response.headers["Cache-Control"] = "private, no-store"
    return await _settings(db_session, course, await get_policy(db_session, course))


@router.put("/{course_uuid}/gradebook/completion")
async def update_completion_policy(
    request: Request,
    response: Response,
    course_uuid: str,
    selection: CompletionSelection,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> CompletionSettings:
    course = await require_grading(request, course_uuid, current_user, db_session)
    response.headers["Cache-Control"] = "private, no-store"
    policy = await set_policy(db_session, course, selection.required_assignment_uuids)
    return await _settings(db_session, course, policy)
