"""What a learner has read and passed on a learning path, and how it grew.

Everything is worked out for the learner, whoever asks, so the learner, their
manager and an admin see the same numbers. Nothing here writes.
"""
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import NamedTuple

from fastapi import HTTPException, Request
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity, ActivityTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter, LockType
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.imagepit_study import (
    StudyCount,
    StudyCounts,
    StudyCourseState,
    StudyDay,
    StudyPlan,
    StudyRecord,
    StudyReport,
    StudyReportChapter,
    StudyReportCourse,
    StudyReportItem,
    StudyReportLesson,
    StudyReportSection,
    StudyReportWork,
    StudySection,
    StudyTrendDay,
)
from src.db.paths import Path, PathCourse, PathEnrollment
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.usergroup_resources import UserGroupResource
from src.security.features_utils.plan_check import check_org_plan
from src.security.org_auth import is_org_member
from src.services.courses.drip import DripChapter, course_drip_settings, drip_states_for_user
from src.services.courses.imagepit_completion import assignment_states
from src.services.courses.locks import batch_accessible_restricted_uuids, is_org_admin
from src.services.folders.folders import _hidden_gated_uuids
from src.services.imagepit_study.access import followed_groups, membership, study_today
from src.services.imagepit_study.lessons import chapter_sections
from src.services.imagepit_study.records import Work, completion_days, study_events, work_kinds
from src.services.paths.paths import learner_path_progress
from src.services.usergroups.common import require_person

TREND_DAYS = 28

# ── which reports ───────────────────────────────────────────────────────


async def _assigned(db: AsyncSession, path_ids: Collection[int], groups: Collection[int]) -> set[int]:
    """Paths assigned to one of the groups, or on its study plan.

    Assigning a path gives the group the courses of the path, so a group has
    the path when it has every published course of it.
    """
    courses: dict[int, set[str]] = defaultdict(set)
    for path_id, course_uuid in (await db.execute(
        select(PathCourse.path_id, Course.course_uuid).join(Course, col(Course.id) == PathCourse.course_id)
        .where(col(PathCourse.path_id).in_(path_ids), Course.published == True)  # noqa: E712
    )).all():
        courses[path_id].add(course_uuid)
    given: dict[int, set[str]] = defaultdict(set)
    for group_id, resource_uuid in (await db.execute(
        select(UserGroupResource.usergroup_id, UserGroupResource.resource_uuid)
        .where(col(UserGroupResource.usergroup_id).in_(groups))
    )).all():
        given[group_id].add(resource_uuid)
    planned = (await db.execute(
        select(StudyPlan.path_id).where(col(StudyPlan.usergroup_id).in_(groups))
    )).scalars().all()
    return {
        path_id for path_id, uuids in courses.items() if any(uuids <= group for group in given.values())
    }.union(planned)


async def _paths(db: AsyncSession, user_id: int, org_id: int, groups: Collection[int] | None = None) -> list[Path]:
    """Paths the learner takes, the latest first; with ``groups``, only those of the groups."""
    try:
        await check_org_plan(org_id, "pro", "Paths", db, feature="paths")
    except HTTPException:
        return []  # Paths are off: the dashboard does not show them either.
    paths = (await db.execute(
        select(Path).join(PathEnrollment, col(PathEnrollment.path_id) == Path.id)
        .where(PathEnrollment.user_id == user_id, Path.org_id == org_id)
        .order_by(col(PathEnrollment.enrolled_at).desc(), col(Path.id).desc())
    )).scalars().all()
    if groups is None:
        return list(paths)
    assigned = await _assigned(db, [path.id for path in paths], groups)
    return [path for path in paths if path.id in assigned]


def _items(paths: Iterable[Path]) -> list[StudyReportItem]:
    return [StudyReportItem(path_uuid=path.path_uuid, name=path.name) for path in paths]


async def list_my_reports(db: AsyncSession, user, org_id: int) -> list[StudyReportItem]:
    return _items(await _paths(db, require_person(user), org_id))


async def list_learner_reports(
    request: Request, db: AsyncSession, user, learner_id: int, org_id: int,
) -> list[StudyReportItem]:
    groups = await followed_groups(request, db, user, learner_id, org_id)
    return _items(await _paths(db, learner_id, org_id, groups))


async def _path_org(db: AsyncSession, path_uuid: str) -> int:
    org_id = (await db.execute(select(Path.org_id).where(Path.path_uuid == path_uuid))).scalars().first()
    if org_id is None:
        raise HTTPException(404, "Path not found")
    return org_id


async def _open(
    db: AsyncSession, user_id: int, org_id: int, path_uuid: str, groups: Collection[int] | None = None,
) -> StudyReport:
    paths = await _paths(db, user_id, org_id, groups)
    path = next((item for item in paths if item.path_uuid == path_uuid), None)
    if path is None:
        raise HTTPException(404, "Path not found")
    return await _report(db, path, user_id, groups)


async def read_my_report(db: AsyncSession, user, path_uuid: str) -> StudyReport:
    user_id = require_person(user)
    return await _open(db, user_id, await _path_org(db, path_uuid), path_uuid)


async def read_learner_report(request: Request, db: AsyncSession, user, learner_id: int, path_uuid: str) -> StudyReport:
    org_id = await _path_org(db, path_uuid)
    groups = await followed_groups(request, db, user, learner_id, org_id)
    return await _open(db, learner_id, org_id, path_uuid, groups)


# ── one report ──────────────────────────────────────────────────────────


class _Lesson(NamedTuple):
    chapter_id: int
    id: int
    uuid: str
    name: str
    type: ActivityTypeEnum
    lock: str | None


@dataclass
class _Chapter:
    id: int
    uuid: str
    name: str
    lock: str | None
    drip_rule: dict | None
    lessons: list[_Lesson] = field(default_factory=list)


async def _outlines(db: AsyncSession, course_ids: Collection[int]) -> dict[int, list[_Chapter]]:
    """Chapters and their published lessons in course order, without the lesson bodies."""
    outlines: dict[int, list[_Chapter]] = defaultdict(list)
    chapters: dict[int, _Chapter] = {}
    for course_id, *fields in (await db.execute(
        select(
            CourseChapter.course_id, Chapter.id, Chapter.chapter_uuid, Chapter.name, Chapter.lock_type,
            Chapter.drip_rule,
        )
        .join(Chapter, (col(Chapter.id) == CourseChapter.chapter_id) & (Chapter.course_id == CourseChapter.course_id))
        .where(col(CourseChapter.course_id).in_(course_ids))
        .order_by(CourseChapter.order, CourseChapter.id)
    )).all():
        chapter = _Chapter(*fields)
        if chapter.id not in chapters:
            chapters[chapter.id] = chapter
            outlines[course_id].append(chapter)
    for row in (await db.execute(
        select(
            ChapterActivity.chapter_id, Activity.id, Activity.activity_uuid, Activity.name, Activity.activity_type,
            Activity.lock_type,
        )
        .join(Activity, col(Activity.id) == ChapterActivity.activity_id)
        .where(col(ChapterActivity.chapter_id).in_(chapters), Activity.published == True)  # noqa: E712
        .order_by(ChapterActivity.order, Activity.id)
    )).all():
        lesson = _Lesson(*row)
        chapters[lesson.chapter_id].lessons.append(lesson)
    return outlines


async def _locked(
    db: AsyncSession, courses: list[Course], outlines: dict[int, list[_Chapter]], user_id: int, org_id: int,
) -> set[int]:
    """Lessons the learner cannot open yet, by the rules of the course page."""
    if await is_org_admin(user_id, org_id, db):
        return set()
    restricted = {
        item.uuid for chapters in outlines.values() for chapter in chapters for item in (chapter, *chapter.lessons)
        if item.lock == LockType.RESTRICTED
    }
    granted = await batch_accessible_restricted_uuids(
        user_id, [*(course.course_uuid for course in courses), *restricted], db,
    )
    restricted -= granted
    locked: set[int] = set()
    for course in courses:
        chapters = outlines[course.id]
        settings = course_drip_settings(course)
        states = settings and await drip_states_for_user(
            course, settings, [DripChapter(chapter.id, chapter.drip_rule, chapter.uuid) for chapter in chapters],
            {chapter.id: [lesson.id for lesson in chapter.lessons] for chapter in chapters}, user_id, db,
        )
        # Access given for the whole course opens every lock in it, but not the schedule.
        locks = set() if course.course_uuid in granted else restricted
        for chapter in chapters:
            closed = chapter.uuid in locks or (states and chapter.id in states and states[chapter.id].locked)
            locked.update(lesson.id for lesson in chapter.lessons if closed or lesson.uuid in locks)
    return locked


@dataclass
class _Tally:
    """Counts of one stretch of a course, and the days that added to them."""

    counts: StudyCounts = field(default_factory=StudyCounts)
    days: dict[str, list[date]] = field(default_factory=lambda: defaultdict(list))

    def add(self, kind: str, done: bool, day: date | None) -> None:
        count: StudyCount = getattr(self.counts, kind)
        count.total += 1
        if done:
            count.done += 1
            # Without a day it was before anything the chart shows.
            self.days[kind].append(day or date.min)

    def include(self, other: "_Tally") -> None:
        for kind in StudyCounts.model_fields:
            count, more = getattr(self.counts, kind), getattr(other.counts, kind)
            count.done += more.done
            count.total += more.total
            self.days[kind] += other.days[kind]


def _trend(tally: _Tally, today: date) -> list[StudyTrendDay]:
    """Running totals; the last day equals the counts."""
    days = {kind: sorted(min(day, today) for day in tally.days[kind]) for kind in StudyCounts.model_fields}
    axis = [today - timedelta(days=back) for back in range(TREND_DAYS, -1, -1)]
    return [
        StudyTrendDay(date=day, **{kind: bisect_right(done, day) for kind, done in days.items()}) for day in axis
    ]


def _passed(work: Work | None, submission, reason: str | None) -> tuple[bool, date | None]:
    """Whether any attempt ended with a pass, and the first day of one.

    The log tells how each attempt was last graded. The submission holds the
    latest attempt, graded or not: once graded, it speaks for that attempt, so
    old work without a log counts too. It also remembers a pass before a retry.
    """
    attempts = {number: (item.passed, item.passed_on) for number, item in work.attempts.items()} if work else {}
    if reason in (None, "failed"):
        number = submission.attempt_number or 1
        attempts[number] = (reason is None, attempts.get(number, (False, None))[1])
    passes = [day for passed, day in attempts.values() if passed]
    return bool(passes) or bool(submission and submission.imagepit_passed), min((day for day in passes if day), default=None)


async def _sections_read(db: AsyncSession, user_id: int, org_id: int) -> dict[tuple[str, str], date]:
    """The first day the learner moved on from each section."""
    return {
        (activity_uuid, section_id): day
        for activity_uuid, section_id, day in (await db.execute(
            select(StudyRecord.activity_uuid, StudyRecord.section_id, func.min(StudyRecord.study_date))
            .where(StudyRecord.user_id == user_id, StudyRecord.org_id == org_id,
                   StudyRecord.finished == True)  # noqa: E712
            .group_by(StudyRecord.activity_uuid, StudyRecord.section_id)
        )).all()
    }


def _known(day: date | None) -> date | None:
    """``completion_days`` marks an unknown day with the earliest date."""
    return None if day == date.min else day


def _lesson(
    lesson: _Lesson, sections: list[StudySection], read: dict[tuple[str, str], date], done: date | None,
    locked: bool, tally: _Tally,
) -> StudyReportLesson:
    """A section is read when the learner moves on from it or finishes the lesson."""
    count, items = StudyCount(total=len(sections)), []
    for section in sections:
        day = min((d for d in (read.get((lesson.uuid, section.section_id)), done) if d), default=None)
        tally.add("sections", day is not None, _known(day))
        count.done += day is not None
        items.append(StudyReportSection(
            section_id=section.section_id, title=section.title, read=day is not None, read_on=_known(day),
        ))
    return StudyReportLesson(
        activity_uuid=lesson.uuid, name=lesson.name, locked=locked, read=count, sections=[] if locked else items,
    )


def _state(course_id: int, completed: Collection[int], runs: dict[int, StatusEnum]) -> StudyCourseState:
    if course_id in completed:
        return "completed"
    if course_id not in runs:
        return "not_started"
    paused = runs[course_id] in (StatusEnum.STATUS_PAUSED, StatusEnum.STATUS_CANCELLED)
    return "paused" if paused else "in_progress"


async def _plan_today(
    db: AsyncSession, path_id: int, user_id: int, today: date, groups: Collection[int] | None,
) -> int | None:
    query = (
        select(StudyPlan.id).join(StudyDay, col(StudyDay.plan_id) == StudyPlan.id)
        .where(StudyPlan.path_id == path_id, StudyDay.study_date == today,
               col(StudyPlan.usergroup_id).in_(membership(user_id)))
        .order_by(StudyPlan.id).limit(1)
    )
    if groups is not None:
        query = query.where(col(StudyPlan.usergroup_id).in_(groups))
    return (await db.execute(query)).scalars().first()


async def _report(db: AsyncSession, path: Path, user_id: int, groups: Collection[int] | None) -> StudyReport:
    org_id, today = path.org_id, study_today()
    rows, completed, progress = await learner_path_progress(db, path, user_id)
    runs = dict((await db.execute(
        select(TrailRun.course_id, TrailRun.status)
        .where(TrailRun.user_id == user_id, col(TrailRun.course_id).in_([course.id for _, course in rows]))
    )).all())
    # Required courses count before they are started, electives once chosen.
    links = [(link, course) for link, course in rows if course.published and (link.required or course.id in runs)]
    courses = [course for _, course in links]
    hidden = await _hidden_gated_uuids(
        db, [(course, course.course_uuid) for course in courses], await is_org_member(user_id, org_id, db), user_id,
    )

    outlines = await _outlines(db, [course.id for course in courses])
    locked = await _locked(db, courses, outlines, user_id, org_id)
    sections: dict[tuple[int, str], list[StudySection]] = defaultdict(list)
    chapter_ids = [chapter.id for chapters in outlines.values() for chapter in chapters]
    for chapter_id, items in (await chapter_sections(db, chapter_ids)).items():
        for item in items:
            sections[chapter_id, item.activity_uuid].append(item)

    logged, _, events = await study_events(db, user_id, org_id)
    finished = await completion_days(db, user_id, org_id, logged)
    read = await _sections_read(db, user_id, org_id)
    states = await assignment_states(db, [course.id for course in courses], user_id)
    kinds = await work_kinds(db, [assignment.assignment_uuid for assignment, _, _ in states])
    graded = {assignment.activity_id: (assignment, submission, reason) for assignment, submission, reason in states}

    whole, retaking, counted = _Tally(), 0, set()
    result: list[StudyReportCourse] = []
    for link, course in links:
        in_course, chapters = _Tally(), []
        for chapter in outlines[course.id]:
            tally = _Tally()
            view = StudyReportChapter(name=chapter.name, counts=tally.counts, lessons=[], work=[])
            for lesson in chapter.lessons:
                if lesson.id in counted:
                    continue  # Also in an earlier chapter.
                counted.add(lesson.id)
                if lesson.type != ActivityTypeEnum.TYPE_ASSIGNMENT:
                    view.lessons.append(_lesson(
                        lesson, sections[chapter.id, lesson.uuid], read, finished.get(lesson.uuid),
                        lesson.id in locked, tally,
                    ))
                elif lesson.id in graded:
                    assignment, submission, reason = graded[lesson.id]
                    passed, day = _passed(events.get(assignment.assignment_uuid), submission, reason)
                    _, kind = kinds[assignment.assignment_uuid]
                    tally.add("quizzes" if kind == "quiz" else "exercises", passed, day)
                    retaking += passed and reason is not None
                    view.work.append(StudyReportWork(
                        activity_uuid=lesson.uuid, name=lesson.name, kind=kind,
                        # A grade that cannot be read is as far from a pass as a failed one.
                        state="failed" if reason == "unavailable" else reason or "passed",
                        passed=passed, passed_on=day, locked=lesson.id in locked,
                    ))
            in_course.include(tally)
            if view.lessons or view.work:
                chapters.append(view)
        whole.include(in_course)
        secret = course.course_uuid in hidden
        result.append(StudyReportCourse(
            course_uuid=course.course_uuid, name="" if secret else course.name, hidden=secret,
            required=link.required, state=_state(course.id, completed, runs), counts=in_course.counts,
            chapters=[] if secret else chapters,
        ))

    return StudyReport(
        path_uuid=path.path_uuid, name=path.name, today=today,
        percent=progress.percent, courses_done=progress.courses_done, courses_needed=progress.courses_needed,
        retaking=retaking, counts=whole.counts, days=_trend(whole, today),
        plan_id=await _plan_today(db, path.id, user_id, today, groups), courses=result,
    )
