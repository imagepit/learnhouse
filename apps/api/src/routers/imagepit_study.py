"""IMAGEPIT: study plans of user groups. Signed-in people only, no API tokens."""
from datetime import date

from fastapi import APIRouter, Depends, Request, Response
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.imagepit_study import (
    StudyCourseOption,
    StudyDraftEntry,
    StudyDraftRequest,
    StudyPlanCreate,
    StudyPlanRead,
    StudyPlanSummary,
    StudyPlanUpdate,
    StudySection,
)
from src.db.users import PublicUser
from src.security.auth import get_current_user
from src.services.imagepit_study import plans


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(dependencies=[Depends(_private)])


@router.get("/plans")
async def list_my_study_plans(
    org_id: int,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyPlanSummary]:
    """Study plans of the groups the caller currently belongs to."""
    return await plans.list_my_plans(db_session, current_user, org_id)


@router.get("/plans/{plan_id}")
async def read_study_plan(
    request: Request,
    plan_id: int,
    start: date,
    end: date,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> StudyPlanRead:
    """One plan between two dates, at most six weeks at a time."""
    return await plans.read_plan(request, db_session, current_user, plan_id, start, end)


@router.put("/plans/{plan_id}")
async def update_study_plan(
    request: Request,
    plan_id: int,
    data: StudyPlanUpdate,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> StudyPlanSummary:
    """Rename a plan or replace its days after today."""
    return await plans.update_plan(request, db_session, current_user, plan_id, data)


@router.delete("/plans/{plan_id}", status_code=204)
async def delete_study_plan(
    request: Request,
    plan_id: int,
    version: int,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> None:
    """Delete a plan that has not started yet."""
    await plans.delete_plan(request, db_session, current_user, plan_id, version)


@router.get("/groups/{group_id}/plans")
async def list_group_study_plans(
    request: Request,
    group_id: int,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyPlanSummary]:
    """Study plans of a group, for those who follow its progress."""
    return await plans.list_group_plans(request, db_session, current_user, group_id)


@router.post("/groups/{group_id}/plans", status_code=201)
async def create_study_plan(
    request: Request,
    group_id: int,
    data: StudyPlanCreate,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> StudyPlanSummary:
    return await plans.create_plan(request, db_session, current_user, group_id, data)


@router.post("/groups/{group_id}/draft")
async def draft_study_plan(
    request: Request,
    group_id: int,
    data: StudyDraftRequest,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyDraftEntry]:
    """Lay a path's chapters out on study days without saving anything."""
    return await plans.draft_schedule(request, db_session, current_user, group_id, data)


@router.get("/groups/{group_id}/courses")
async def list_study_courses(
    request: Request,
    group_id: int,
    path_uuid: str,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyCourseOption]:
    """Courses and chapters of a path that can be scheduled."""
    return await plans.course_options(request, db_session, current_user, group_id, path_uuid)


@router.get("/groups/{group_id}/sections")
async def list_study_sections(
    request: Request,
    group_id: int,
    path_uuid: str,
    chapter_uuid: str,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudySection]:
    """Lessons and headings of one chapter, to pick for a day."""
    return await plans.section_options(request, db_session, current_user, group_id, path_uuid, chapter_uuid)
