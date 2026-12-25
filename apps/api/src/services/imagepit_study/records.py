"""What a learner studied, day by day.

Sections come from ``imagepit_study_record``. Finished lessons, hand-ins and
grades come from the audit log, which keeps each of them with its time.
Nothing here writes to progress, submissions or grades.
"""
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from fastapi import HTTPException, Request
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity, ActivityTypeEnum
from src.db.courses.assignments import Assignment, AssignmentTask, AssignmentTaskTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.imagepit_study import StudyDay, StudyRecord, StudyResult, StudySection, StudySectionVisit
from src.db.trail_runs import TrailRun
from src.db.trail_steps import TrailStep
from src.db.user_audit_events import UserAuditEvent, UserAuditEventType as Event
from src.services.courses.activities.access import verify_activity_reader_access
from src.services.imagepit_study.access import study_date, study_today
from src.services.imagepit_study.lessons import chapter_sections
from src.services.usergroups.common import require_person

# ── recording ───────────────────────────────────────────────────────────


async def record_section(request: Request, db: AsyncSession, user, data: StudySectionVisit) -> None:
    """Note that the caller had a section open today, or moved on from it.

    Someone who has not enrolled is previewing: that is no study to record.
    """
    user_id = require_person(user)
    row = (await db.execute(
        select(Activity, Course, Chapter)
        .join(Course, col(Course.id) == Activity.course_id)
        .join(ChapterActivity, col(ChapterActivity.activity_id) == Activity.id)
        .join(Chapter, col(Chapter.id) == ChapterActivity.chapter_id)
        .where(Activity.activity_uuid == data.activity_uuid)
    )).first()
    if row is None:
        raise HTTPException(404, "Activity not found")
    activity, course, chapter = row
    enrolled = select(TrailRun.id).where(TrailRun.course_id == course.id, TrailRun.user_id == user_id)
    if not (activity.published and course.published) or (await db.execute(enrolled)).first() is None:
        return
    await verify_activity_reader_access(request, activity, course, user, db, parent_chapter=chapter)
    title = next((
        item.title for item in (await chapter_sections(db, [chapter.id]))[chapter.id]
        if (item.activity_uuid, item.section_id) == (activity.activity_uuid, data.section_id) and item.section_id
    ), None)
    if title is None:
        raise HTTPException(404, "Section not found")

    names = {
        "course_name": course.name, "chapter_name": chapter.name, "activity_name": activity.name, "title": title,
    }
    key = {
        "user_id": user_id, "activity_uuid": activity.activity_uuid,
        "section_id": data.section_id, "study_date": study_today(),
    }
    saved = select(StudyRecord).filter_by(**key)
    record = (await db.execute(saved)).scalars().first()
    if record is None:
        record = StudyRecord(org_id=course.org_id, finished=data.finished, **key, **names)
        try:
            async with db.begin_nested():
                db.add(record)
        except IntegrityError:
            # The same section was reported twice at once.
            record = (await db.execute(saved)).scalars().one()
    if data.finished and not record.finished:
        record.finished = True
    await db.commit()


# ── reading ─────────────────────────────────────────────────────────────


@dataclass
class _Place:
    """Where a lesson stands in its course right now."""

    activity: Activity
    chapter: Optional[Chapter]
    course: Course
    order: tuple


@dataclass
class Attempt:
    """The grades of one attempt: whether the last one passes, and the first day one did."""

    passed: bool = False
    passed_on: Optional[date] = None


@dataclass
class Work:
    """What the audit log says about one assignment."""

    submitted: set[date] = field(default_factory=set)
    # The last grade of each day.
    passed: dict[date, bool] = field(default_factory=dict)
    attempts: dict[int, Attempt] = field(default_factory=lambda: defaultdict(Attempt))
    course_name: str = ""


async def _places(db: AsyncSession, activity_uuids: Iterable[str]) -> dict[str, _Place]:
    rows = (await db.execute(
        select(Activity, Course, Chapter, CourseChapter.order, ChapterActivity.order)
        .join(Course, col(Course.id) == Activity.course_id)
        .outerjoin(ChapterActivity, col(ChapterActivity.activity_id) == Activity.id)
        .outerjoin(Chapter, col(Chapter.id) == ChapterActivity.chapter_id)
        .outerjoin(CourseChapter, col(CourseChapter.chapter_id) == Chapter.id)
        .where(col(Activity.activity_uuid).in_(set(activity_uuids)))
    )).all()
    return {
        activity.activity_uuid: _Place(
            activity, chapter, course, (course.id, chapter_order or 0, order or 0, activity.id),
        )
        for activity, course, chapter, chapter_order, order in rows
    }


def _passed(grade: dict) -> bool:
    """The rule of course completion: points to win, points won, and a pass."""
    return (grade.get("max_grade") or 0) > 0 and (grade.get("grade") or 0) > 0 and grade.get("passed") is True


async def study_events(
    db: AsyncSession, user_id: int, org_id: int,
) -> tuple[dict[str, date], dict[str, str], dict[str, Work]]:
    """The last day each lesson was finished, its course, and all work handed in."""
    finished: dict[str, date] = {}
    courses: dict[str, str] = {}
    work: dict[str, Work] = defaultdict(Work)
    for event_type, target, metadata, created_at in (await db.execute(
        select(UserAuditEvent.event_type, UserAuditEvent.target_uuid, UserAuditEvent.audit_metadata,
               UserAuditEvent.created_at)
        .where(
            UserAuditEvent.user_id == user_id, UserAuditEvent.org_id == org_id,
            col(UserAuditEvent.event_type).in_(
                (Event.ACTIVITY_COMPLETED, Event.ASSIGNMENT_SUBMITTED, Event.ASSIGNMENT_GRADED)
            ),
        )
        .order_by(UserAuditEvent.created_at, UserAuditEvent.id)
    )).all():
        day, metadata = study_date(created_at), metadata or {}
        if event_type == Event.ACTIVITY_COMPLETED:
            finished[target] = day
            courses[target] = metadata.get("course_name") or ""
            continue
        item = work[target]
        item.course_name = metadata.get("course_name") or item.course_name
        if event_type == Event.ASSIGNMENT_SUBMITTED:
            item.submitted.add(day)
        else:
            item.passed[day] = passed = _passed(metadata)
            attempt = item.attempts[metadata.get("attempt_number") or 1]
            attempt.passed = passed
            if passed:
                attempt.passed_on = attempt.passed_on or day
    return finished, courses, work


def _step_date(created: str) -> date:
    """``TrailStep`` keeps server time, which is UTC, as text without a zone."""
    try:
        return study_date(datetime.fromisoformat(created))
    except ValueError:
        # Unknown: before anything that has a date.
        return date.min


async def completion_days(
    db: AsyncSession, user_id: int, org_id: int, logged: Mapping[str, date],
) -> dict[str, date]:
    """Lessons that count as finished now, by the day that happened.

    Undoing a completion removes its step, so the log alone is not enough. A
    lesson that no longer exists has no step either; there the log decides.
    """
    done = {
        uuid: logged.get(uuid) or _step_date(created)
        for uuid, created in (await db.execute(
            select(Activity.activity_uuid, TrailStep.creation_date)
            .join(TrailStep, col(TrailStep.activity_id) == Activity.id)
            .where(
                TrailStep.user_id == user_id, TrailStep.org_id == org_id,
                TrailStep.complete == True,  # noqa: E712
                Activity.activity_type != ActivityTypeEnum.TYPE_ASSIGNMENT,
            )
        )).all()
    }
    kept = set((await db.execute(
        select(Activity.activity_uuid).where(col(Activity.activity_uuid).in_(logged.keys() - done.keys()))
    )).scalars().all())
    return {**{uuid: day for uuid, day in logged.items() if uuid not in kept}, **done}


async def planned_lessons(db: AsyncSession, plan_id: int, start: date, end: date) -> dict[date, set[str]]:
    """Lessons the plan covers on each day: the ones picked, or all of the chapter."""
    days = (await db.execute(
        select(StudyDay).where(StudyDay.plan_id == plan_id, StudyDay.study_date >= start, StudyDay.study_date <= end)
    )).scalars().all()
    chapters: dict[int, set[str]] = defaultdict(set)
    for chapter_id, activity_uuid in (await db.execute(
        select(ChapterActivity.chapter_id, Activity.activity_uuid)
        .join(Activity, col(Activity.id) == ChapterActivity.activity_id)
        .where(col(ChapterActivity.chapter_id).in_({day.chapter_id for day in days if not day.sections}))
    )).all():
        chapters[chapter_id].add(activity_uuid)
    planned: dict[date, set[str]] = defaultdict(set)
    for day in days:
        planned[day.study_date] |= (
            {item["activity_uuid"] for item in day.sections} if day.sections else chapters[day.chapter_id]
        )
    return planned


async def work_kinds(db: AsyncSession, assignment_uuids: Iterable[str]) -> dict[str, tuple[str, str]]:
    """Each assignment's lesson, and "quiz" when all its tasks are multiple choice."""
    quiz = func.count(AssignmentTask.id).filter(AssignmentTask.assignment_type == AssignmentTaskTypeEnum.QUIZ)
    return {
        assignment_uuid: (activity_uuid, "quiz" if tasks and tasks == quizzes else "exercise")
        for assignment_uuid, activity_uuid, tasks, quizzes in (await db.execute(
            select(Assignment.assignment_uuid, Activity.activity_uuid, func.count(AssignmentTask.id), quiz)
            .join(Activity, col(Activity.id) == Assignment.activity_id)
            .outerjoin(AssignmentTask, col(AssignmentTask.assignment_id) == Assignment.id)
            .where(col(Assignment.assignment_uuid).in_(set(assignment_uuids)))
            .group_by(Assignment.id, Assignment.assignment_uuid, Activity.activity_uuid)
        )).all()
    }


@dataclass
class _Log:
    """Results between two days, each with its place in the course."""

    start: date
    end: date
    planned: Mapping[date, set[str]] | None
    places: dict[str, _Place]
    days: dict[date, list[tuple[tuple, StudyResult]]] = field(default_factory=lambda: defaultdict(list))

    def covers(self, day: date) -> bool:
        return self.start <= day <= self.end

    def add(self, day: date, uuid: str, position: int, off_plan: str | None, **fields) -> None:
        if not self.covers(day):
            return
        place = self.places.get(uuid)
        # What a deleted lesson was planned for can no longer be told.
        if place is None or self.planned is None or uuid in self.planned.get(day, ()):
            off_plan = None
        names = {
            "course_name": place.course.name, "course_uuid": place.course.course_uuid,
            "chapter_name": place.chapter.name if place.chapter else "",
            "activity_name": place.activity.name, "activity_uuid": uuid,
        } if place else {"course_uuid": None, "activity_uuid": None}
        result = StudyResult(**{"chapter_name": "", "activity_name": "", **fields, **names}, off_plan=off_plan)
        # Deleted lessons go last.
        order = (0, *place.order, position) if place else (1, result.course_name, uuid, position)
        self.days[day].append((order, result))


def _add_lesson(
    log: _Log, uuid: str, rows: list[StudyRecord], sections: list[StudySection], done: date | None, course_name: str,
) -> None:
    moved_on: dict[str, date] = {}
    for row in rows:
        if row.finished:
            moved_on.setdefault(row.section_id, row.study_date)

    def read_on(section_id: str) -> date | None:
        """A section is read when the learner moves on from it or finishes the lesson."""
        return min((day for day in (moved_on.get(section_id), done) if day), default=None)

    positions = {item.section_id: index for index, item in enumerate(sections)}
    for row in rows:
        first = read_on(row.section_id)
        state = "learned"
        if first and first <= row.study_date:
            state = "read" if first == row.study_date else "reread"
        log.add(
            row.study_date, uuid, positions.get(row.section_id, row.id), "review" if state == "reread" else "extra",
            kind="section", state=state, section_id=row.section_id, title=row.title,
            course_name=row.course_name, chapter_name=row.chapter_name, activity_name=row.activity_name,
        )
    if done is None or not log.covers(done):
        return
    opened = {row.section_id for row in rows if row.study_date == done}
    for item in sections:
        if item.section_id not in opened and read_on(item.section_id) == done:
            log.add(done, uuid, positions[item.section_id], "extra", kind="section", state="read",
                    section_id=item.section_id, title=item.title)
    if not sections and not opened:
        last = rows[-1] if rows else None
        log.add(done, uuid, 0, "extra", kind="lesson", state="completed",
                course_name=last.course_name if last else course_name,
                chapter_name=last.chapter_name if last else "", activity_name=last.activity_name if last else "")


def _add_work(log: _Log, uuid: str, kind: str, work: Work) -> None:
    for day in work.submitted | work.passed.keys():
        state = "submitted"
        if day in work.passed:
            state = "passed" if work.passed[day] else "failed"
        off_plan = None  # A grade that arrives on a later day is not study.
        if day in work.submitted:
            off_plan = "review" if min(work.submitted) < day else "extra"
        log.add(day, uuid, 0, off_plan, kind=kind, state=state, course_name=work.course_name)


async def day_results(
    db: AsyncSession, user_id: int, org_id: int, start: date, end: date,
    planned: Mapping[date, set[str]] | None,
) -> dict[date, list[StudyResult]]:
    """Everything the learner did in the organization between two days, in course order.

    ``planned`` tells which lessons each day was meant for; None when there is
    no plan to compare with.
    """
    records: dict[str, list[StudyRecord]] = defaultdict(list)
    for record in (await db.execute(
        select(StudyRecord)
        .where(StudyRecord.user_id == user_id, StudyRecord.org_id == org_id, StudyRecord.study_date <= end)
        .order_by(StudyRecord.study_date, StudyRecord.id)
    )).scalars():
        records[record.activity_uuid].append(record)
    logged, course_names, work = await study_events(db, user_id, org_id)
    completed = await completion_days(db, user_id, org_id, logged)

    log = _Log(start, end, planned, {})
    finished = {uuid for uuid, day in completed.items() if log.covers(day)}
    opened = {uuid for uuid, rows in records.items() if rows[-1].study_date >= start}
    work = {uuid: item for uuid, item in work.items() if any(map(log.covers, item.submitted | item.passed.keys()))}
    kinds = await work_kinds(db, work)
    log.places = await _places(db, [*finished, *opened, *(uuid for uuid, _ in kinds.values())])

    sections: dict[str, list[StudySection]] = defaultdict(list)
    chapters = {log.places[uuid].chapter.id for uuid in finished if uuid in log.places and log.places[uuid].chapter}
    for items in (await chapter_sections(db, chapters)).values():
        for item in items:
            if item.section_id:
                sections[item.activity_uuid].append(item)

    for uuid in finished | opened:
        _add_lesson(log, uuid, records.get(uuid, []), sections[uuid], completed.get(uuid), course_names.get(uuid, ""))
    for assignment_uuid, item in work.items():
        uuid, kind = kinds.get(assignment_uuid, (assignment_uuid, "assignment"))
        _add_work(log, uuid, kind, item)
    return {day: [result for _, result in sorted(items, key=lambda item: item[0])] for day, items in log.days.items()}
