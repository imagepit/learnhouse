from fastapi import Request
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.courses import Course
from src.db.users import PublicUser
from src.services.imagepit_learning.gradebook import (
    CourseGradebook,
    GradebookLearner as GradebookLearner,
    read_course_gradebook as read_course_gradebook,
    require_grading,
)


async def get_course_gradebook(
    request: Request, course_uuid: str, current_user: PublicUser, db: AsyncSession
) -> CourseGradebook:
    course = await require_course_gradebook_access(request, course_uuid, current_user, db)
    return await read_course_gradebook(course, db)


async def require_course_gradebook_access(
    request: Request, course_uuid: str, current_user: PublicUser, db: AsyncSession
) -> Course:
    await require_grading(request, course_uuid, current_user, db)
    return (await db.exec(select(Course).where(Course.course_uuid == course_uuid))).one()
