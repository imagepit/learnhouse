"""IMAGEPIT: コース成績表・企業別レポートの API ルーター（CORE-224・CORE-225・CORE-231）。

上流の routers/courses/courses.py から分離し、上流更新時の衝突をなくす。
"""

from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.concurrency import run_in_threadpool

from src.core.events.database import get_db_session
from src.db.users import PublicUser
from src.db.courses.imagepit_completion import CompletionPolicy, CompletionSelection
from src.services.courses.imagepit_completion import get_policy, set_policy
from src.security.auth import get_current_user
from src.services.courses.course_gradebook import (
    CourseGradebook,
    get_course_gradebook,
    require_course_gradebook_access,
)
from src.services.courses.course_report import (
    CourseReportCohort,
    list_course_report_cohorts,
    prepare_course_report,
    render_course_report,
    render_course_report_csv,
)

router = APIRouter()


@router.get("/{course_uuid}/gradebook", response_model=CourseGradebook)
async def api_get_course_gradebook(
    request: Request,
    response: Response,
    course_uuid: str,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> CourseGradebook:
    gradebook = await get_course_gradebook(request, course_uuid, current_user, db_session)
    response.headers["Cache-Control"] = "private, no-store"
    return gradebook


@router.get("/{course_uuid}/gradebook/completion", response_model=CompletionPolicy)
async def read_completion_policy(
    request: Request,
    response: Response,
    course_uuid: str,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> CompletionPolicy:
    course = await require_course_gradebook_access(request, course_uuid, current_user, db_session)
    response.headers["Cache-Control"] = "private, no-store"
    return await get_policy(db_session, course)


@router.put("/{course_uuid}/gradebook/completion", response_model=CompletionPolicy)
async def update_completion_policy(
    request: Request,
    response: Response,
    course_uuid: str,
    selection: CompletionSelection,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> CompletionPolicy:
    course = await require_course_gradebook_access(request, course_uuid, current_user, db_session)
    response.headers["Cache-Control"] = "private, no-store"
    return await set_policy(db_session, course, selection.required_assignment_uuids)


@router.get("/{course_uuid}/gradebook/report-cohorts", response_model=list[CourseReportCohort])
async def api_list_course_report_cohorts(
    request: Request,
    response: Response,
    course_uuid: str,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[CourseReportCohort]:
    course = await require_course_gradebook_access(request, course_uuid, current_user, db_session)
    response.headers["Cache-Control"] = "private, no-store"
    return await list_course_report_cohorts(course, db_session)


@router.post(
    "/{course_uuid}/gradebook/report.{format}",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}, "text/csv": {}}}},
)
async def api_download_course_report(
    request: Request,
    course_uuid: str,
    format: Literal["pdf", "csv"],
    selection: CourseReportCohort,
    current_user: PublicUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    course = await require_course_gradebook_access(request, course_uuid, current_user, db_session)
    report = await prepare_course_report(course, selection, db_session)
    # Release the read transaction before the CPU-bound font subsetting.
    await db_session.rollback()
    render, media_type = (
        (render_course_report, "application/pdf")
        if format == "pdf"
        else (render_course_report_csv, "text/csv")
    )
    content = await run_in_threadpool(render, report)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="course-report-{selection.group_id}.{format}"',
            "Cache-Control": "private, no-store",
        },
    )
