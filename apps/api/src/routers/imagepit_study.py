"""IMAGEPIT: study plans of user groups, and what learners study, write and achieve.

Signed-in people only, no API tokens. A learner's own days and what others see
of them are separate routes with separate answers: drafts stay on the first.
"""
from datetime import date

from fastapi import APIRouter, Depends, Request, Response
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.imagepit_study import (
    StudyCommentCreate,
    StudyCommentRead,
    StudyCourseOption,
    StudyDraftEntry,
    StudyDraftRequest,
    StudyJournalRead,
    StudyJournalSave,
    StudyLearnerDay,
    StudyOwnDay,
    StudyPlanCreate,
    StudyPlanItem,
    StudyPlanRead,
    StudyPlanSummary,
    StudyPlanUpdate,
    StudyReport,
    StudyReportItem,
    StudySection,
    StudySectionVisit,
)
from src.db.users import PublicUser
from src.security.auth import get_current_user
from src.services.imagepit_study import journals, plans, records, report


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(dependencies=[Depends(_private)])


@router.get("/plans")
async def list_my_study_plans(
    org_id: int,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyPlanItem]:
    """Study plans of the caller's current groups, and closed ones they wrote for."""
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


# ── what learners study and write ───────────────────────────────────────


@router.post("/sections", status_code=204)
async def record_study_section(
    request: Request,
    data: StudySectionVisit,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> None:
    """Record that an enrolled learner has read in a section today."""
    await records.record_section(request, db_session, current_user, data)


@router.get("/plans/{plan_id}/days")
async def list_my_study_days(
    plan_id: int,
    start: date,
    end: date,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyOwnDay]:
    """What the caller studied and wrote, drafts included, on days that have anything."""
    return await journals.own_days(db_session, current_user, plan_id, start, end)


@router.put("/plans/{plan_id}/days/{day}/journal")
async def save_study_journal(
    plan_id: int,
    day: date,
    data: StudyJournalSave,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> StudyJournalRead:
    """Save the caller's draft of a day, or save and share it."""
    return await journals.save_journal(db_session, current_user, plan_id, day, data)


@router.delete("/plans/{plan_id}/days/{day}/share")
async def unshare_study_journal(
    plan_id: int,
    day: date,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> StudyJournalRead:
    """Take a shared day back; the draft and its comments stay with the caller."""
    return await journals.unshare_journal(db_session, current_user, plan_id, day)


@router.get("/learners/{user_id}/plans")
async def list_learner_study_plans(
    request: Request,
    user_id: int,
    org_id: int,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyPlanItem]:
    """Plans on which the caller may follow a learner."""
    return await plans.list_learner_plans(request, db_session, current_user, user_id, org_id)


@router.get("/learners/{user_id}/plans/{plan_id}/days")
async def list_learner_study_days(
    request: Request,
    user_id: int,
    plan_id: int,
    start: date,
    end: date,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyLearnerDay]:
    """What a learner studied and shared, on days that have anything."""
    return await journals.learner_days(request, db_session, current_user, user_id, plan_id, start, end)


@router.post("/learners/{user_id}/plans/{plan_id}/days/{day}/comments", status_code=201)
async def comment_on_study_journal(
    request: Request,
    user_id: int,
    plan_id: int,
    day: date,
    data: StudyCommentCreate,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyCommentRead]:
    """Comment on a shared day. Returns all comments of the day."""
    return await journals.add_comment(request, db_session, current_user, user_id, plan_id, day, data)


@router.delete("/comments/{comment_id}", status_code=204)
async def delete_study_comment(
    comment_id: int,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> None:
    """Delete one of the caller's own comments."""
    await journals.delete_comment(db_session, current_user, comment_id)


# ── learning results on a path ──────────────────────────────────────────


@router.get("/reports")
async def list_my_study_reports(
    org_id: int,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyReportItem]:
    """Learning paths the caller takes."""
    return await report.list_my_reports(db_session, current_user, org_id)


@router.get("/reports/{path_uuid}")
async def read_my_study_report(
    path_uuid: str,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> StudyReport:
    """What the caller has read and passed on a path."""
    return await report.read_my_report(db_session, current_user, path_uuid)


@router.get("/learners/{user_id}/reports")
async def list_learner_study_reports(
    request: Request,
    user_id: int,
    org_id: int,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[StudyReportItem]:
    """Learning paths on which the caller may follow a learner."""
    return await report.list_learner_reports(request, db_session, current_user, user_id, org_id)


@router.get("/learners/{user_id}/reports/{path_uuid}")
async def read_learner_study_report(
    request: Request,
    user_id: int,
    path_uuid: str,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> StudyReport:
    """The report as the learner sees it."""
    return await report.read_learner_report(request, db_session, current_user, user_id, path_uuid)
