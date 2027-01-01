"""What a learner has read and passed on a learning path, and how it grew.

Everything is worked out for the learner, whoever asks, so the learner, their
manager and an admin see the same numbers. Nothing here writes.
"""
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta

from fastapi import HTTPException, Request
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.imagepit_study import (
    StudyCount,
    StudyCounts,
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
    StudyTrendDay,
)
from src.db.paths import Path
from src.security.features_utils.plan_check import check_org_plan
from src.services.imagepit_learning.models import Attempt, LessonStatus, Section
from src.services.imagepit_learning.outline import (
    assigned_groups,
    enrolled_paths,
    path_status,
)
from src.services.imagepit_study.access import followed_groups, membership, study_today
from src.services.imagepit_study.records import Work, study_events
from src.services.paths.paths import learner_path_progress
from src.services.usergroups.common import require_person

TREND_DAYS = 28

# ── which reports ───────────────────────────────────────────────────────


async def _assigned(db: AsyncSession, path_ids: Collection[int], groups: Collection[int]) -> set[int]:
    """Paths assigned to one of the groups, or on its study plan.

    Assigning a path gives the group the courses of the path, so a group has
    the path when it has every published course of it.
    """
    assigned = await assigned_groups(db, path_ids, groups)
    planned = (await db.execute(
        select(StudyPlan.path_id).where(col(StudyPlan.usergroup_id).in_(groups))
    )).scalars().all()
    return {path_id for path_id, group_ids in assigned.items() if group_ids}.union(planned)


async def _paths(db: AsyncSession, user_id: int, org_id: int, groups: Collection[int] | None = None) -> list[Path]:
    """Paths the learner takes, the latest first; with ``groups``, only those of the groups."""
    paths = await enrolled_paths(db, user_id, org_id, check_org_plan)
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


def _passed(work: Work | None, submission: Attempt) -> tuple[bool, date | None]:
    """Whether any attempt ended with a pass, and the first day of one.

    The log tells how each attempt was last graded. The submission holds the
    latest attempt, graded or not: once graded, it speaks for that attempt, so
    old work without a log counts too. It also remembers a pass before a retry.
    """
    attempts = {number: (item.passed, item.passed_on) for number, item in work.attempts.items()} if work else {}
    if submission.state in ("passed", "failed"):
        number = submission.attempt_number or 1
        attempts[number] = (submission.state == "passed", attempts.get(number, (False, None))[1])
    passes = [day for passed, day in attempts.values() if passed]
    return bool(passes) or submission.passed_before, min((day for day in passes if day), default=None)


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
    """日時不明の記録には日付を表示しない。"""
    return None if day == date.min else day


def _lesson(
    lesson: LessonStatus, sections: list[Section], read: dict[tuple[str, str], date], done: date | None,
    locked: bool, tally: _Tally,
) -> StudyReportLesson:
    """A section is read when the learner moves on from it or finishes the lesson."""
    count, items = StudyCount(total=len(sections)), []
    for section in sections:
        day = min((d for d in (read.get((lesson.activity_uuid, section.section_id)), done) if d), default=None)
        tally.add("sections", day is not None, _known(day))
        count.done += day is not None
        items.append(StudyReportSection(
            section_id=section.section_id, title=section.title, read=day is not None, read_on=_known(day),
        ))
    return StudyReportLesson(
        activity_uuid=lesson.activity_uuid, name=lesson.name, locked=locked, read=count, sections=[] if locked else items,
    )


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
    status = await path_status(db, path, user_id, learner_path_progress)
    progress = status.progress
    finished, _, events = await study_events(db, user_id, org_id)
    read = await _sections_read(db, user_id, org_id)

    whole, retaking, counted = _Tally(), 0, set()
    result: list[StudyReportCourse] = []
    for course in status.courses:
        in_course, chapters = _Tally(), []
        for chapter in course.chapters:
            tally = _Tally()
            view = StudyReportChapter(name=chapter.name, counts=tally.counts, lessons=[], work=[])
            for lesson in chapter.lessons:
                if lesson.activity_uuid in counted:
                    continue
                counted.add(lesson.activity_uuid)
                assignment = lesson.assignment
                if assignment is None:
                    view.lessons.append(_lesson(
                        lesson, lesson.sections, read, finished.get(lesson.activity_uuid), lesson.locked, tally,
                    ))
                else:
                    passed, day = _passed(events.get(assignment.assignment_uuid), assignment)
                    tally.add("quizzes" if assignment.kind == "quiz" else "exercises", passed, day)
                    retaking += passed and assignment.state != "passed"
                    view.work.append(StudyReportWork(
                        activity_uuid=lesson.activity_uuid, name=lesson.name, kind=assignment.kind,
                        state="failed" if assignment.state == "unavailable" else assignment.state,
                        passed=passed, passed_on=day, locked=lesson.locked,
                    ))
            in_course.include(tally)
            if view.lessons or view.work:
                chapters.append(view)
        whole.include(in_course)
        secret = course.hidden
        result.append(StudyReportCourse(
            course_uuid=course.course_uuid, name="" if secret else course.name, hidden=secret,
            required=course.required, state=course.state, counts=in_course.counts,
            chapters=[] if secret else chapters,
        ))

    return StudyReport(
        path_uuid=path.path_uuid, name=path.name, today=today,
        percent=progress.percent, courses_done=progress.courses_done, courses_needed=progress.courses_needed,
        retaking=retaking, counts=whole.counts, days=_trend(whole, today),
        plan_id=await _plan_today(db, path.id, user_id, today, groups), courses=result,
    )
