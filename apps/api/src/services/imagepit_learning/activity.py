from collections.abc import Iterable
from datetime import datetime, timezone

from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity, ActivityTypeEnum
from src.db.courses.assignments import (
    Assignment,
    AssignmentTask,
    AssignmentTaskTypeEnum,
)
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.trail_steps import TrailStep
from src.db.user_audit_events import UserAuditEvent, UserAuditEventType as Event
from src.services.imagepit_learning import models as m
from src.services.imagepit_learning.lessons import chapter_lessons
from src.services.usergroups.common import aware


async def work_kinds(db: AsyncSession, assignment_uuids: Iterable[str], org_id: int) -> dict[str, tuple[str, str]]:
    """全問が選択式のときだけクイズにする。"""
    quiz = func.count(AssignmentTask.id).filter(AssignmentTask.assignment_type == AssignmentTaskTypeEnum.QUIZ)
    return {
        assignment_uuid: (activity_uuid, "quiz" if tasks and tasks == quizzes else "exercise")
        for assignment_uuid, activity_uuid, tasks, quizzes in (await db.execute(
            select(Assignment.assignment_uuid, Activity.activity_uuid, func.count(AssignmentTask.id), quiz)
            .join(Activity, col(Activity.id) == Assignment.activity_id)
            .outerjoin(AssignmentTask, col(AssignmentTask.assignment_id) == Assignment.id)
            .where(Assignment.org_id == org_id, Activity.org_id == org_id, col(Assignment.assignment_uuid).in_(set(assignment_uuids)))
            .group_by(Assignment.id, Assignment.assignment_uuid, Activity.activity_uuid)
        )).all()
    }


def _step_time(created: str) -> datetime | None:
    try:
        return aware(datetime.fromisoformat(created)).astimezone(timezone.utc)
    except ValueError:
        return None


async def _completions(db: AsyncSession, user_id: int, org_id: int, logged: dict[str, datetime]):
    # 取り消しは現在の完了記録で判定し、削除済みの教材だけは履歴を使う。
    done = {
        uuid: logged.get(uuid) or _step_time(created)
        for uuid, created in (await db.execute(
            select(Activity.activity_uuid, TrailStep.creation_date)
            .join(TrailStep, col(TrailStep.activity_id) == Activity.id)
            .where(
                TrailStep.user_id == user_id, TrailStep.org_id == org_id, Activity.org_id == org_id,
                TrailStep.complete == True,  # noqa: E712
                Activity.activity_type != ActivityTypeEnum.TYPE_ASSIGNMENT,
            )
        )).all()
    }
    kept = set((await db.execute(
        select(Activity.activity_uuid).where(col(Activity.activity_uuid).in_(logged.keys() - done.keys()))
    )).scalars().all())
    return {**{uuid: day for uuid, day in logged.items() if uuid not in kept}, **done}


async def history(db: AsyncSession, user_id: int, org_id: int) -> m.ActivityLog:
    logged, names = {}, {}
    submitted, graded = [], []
    for event_type, target, metadata, created_at in (await db.execute(
        select(UserAuditEvent.event_type, UserAuditEvent.target_uuid, UserAuditEvent.audit_metadata,
               UserAuditEvent.created_at)
        .where(
            UserAuditEvent.user_id == user_id, UserAuditEvent.org_id == org_id,
            col(UserAuditEvent.target_uuid).is_not(None),
            col(UserAuditEvent.event_type).in_(
                (Event.ACTIVITY_COMPLETED, Event.ASSIGNMENT_SUBMITTED, Event.ASSIGNMENT_GRADED)
            ),
        )
        .order_by(UserAuditEvent.created_at, UserAuditEvent.id)
    )).all():
        metadata = metadata or {}
        at = aware(created_at).astimezone(timezone.utc)
        course_name = metadata.get("course_name") or ""
        if event_type == Event.ACTIVITY_COMPLETED:
            logged[target], names[target] = at, course_name
        elif event_type == Event.ASSIGNMENT_SUBMITTED:
            submitted.append(m.Submitted(assignment_uuid=target, at=at, course_name=course_name))
        else:
            passed = ((metadata.get("max_grade") or 0) > 0 and (metadata.get("grade") or 0) > 0
                      and metadata.get("passed") is True)
            graded.append(m.Graded(assignment_uuid=target, at=at, course_name=course_name,
                                   attempt_number=metadata.get("attempt_number") or 1, passed=passed))
    completed = await _completions(db, user_id, org_id, logged)
    return m.ActivityLog(
        completed=[m.Completed(activity_uuid=uuid, completed_at=at, course_name=names.get(uuid, ""))
                   for uuid, at in completed.items()],
        submitted=submitted, graded=graded, assignments={}, lessons={},
    )


async def places(db: AsyncSession, org_id: int, uuids: Iterable[str]) -> dict[str, m.Place]:
    rows = (await db.execute(
        select(Activity.activity_uuid, Activity.name, Activity.id, Course.id, Course.course_uuid, Course.name,
               col(Chapter.id).label("chapter_id"), Chapter.chapter_uuid, Chapter.name, CourseChapter.order, ChapterActivity.order)
        .select_from(Activity)
        .join(Course, col(Course.id) == Activity.course_id)
        .outerjoin(ChapterActivity, col(ChapterActivity.activity_id) == Activity.id)
        .outerjoin(Chapter, (col(Chapter.id) == ChapterActivity.chapter_id) & (Chapter.org_id == org_id))
        .outerjoin(CourseChapter, col(CourseChapter.chapter_id) == Chapter.id)
        .where(Activity.org_id == org_id, Course.org_id == org_id, col(Activity.activity_uuid).in_(set(uuids)))
    )).all()
    chapters = await chapter_lessons(db, {row.chapter_id for row in rows if row.chapter_id})
    sections = {item.activity_uuid: item.sections for items in chapters.values() for item in items}
    return {
        uuid: m.Place(name=name, chapter_uuid=chapter_uuid, chapter_name=chapter_name,
                      course_uuid=course_uuid, course_name=course_name, sections=sections.get(uuid, []),
                      order=(course_id, chapter_order or 0, order or 0, activity_id))
        for uuid, name, activity_id, course_id, course_uuid, course_name, _, chapter_uuid, chapter_name,
        chapter_order, order in rows
    }


async def activity_log(db: AsyncSession, user_id: int, query: m.ActivityQuery) -> m.ActivityLog:
    log = await history(db, user_id, query.org_id)
    events = [*log.submitted, *log.graded]
    kinds = await work_kinds(db, {e.assignment_uuid for e in events}, query.org_id)
    log.assignments = {key: m.Assignment(activity_uuid=uuid, kind=kind) for key, (uuid, kind) in kinds.items()}

    def covers(at):
        return (at is not None and (query.since is not None or query.until is not None)
                and (query.since is None or query.since <= at) and (query.until is None or at < query.until))

    uuids = set(query.activity_uuids)
    uuids.update(e.activity_uuid for e in log.completed if covers(e.completed_at))
    uuids.update(kinds[e.assignment_uuid][0] for e in events if e.assignment_uuid in kinds and covers(e.at))
    log.lessons = await places(db, query.org_id, uuids)
    return log
