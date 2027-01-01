"""What a learner studied, day by day.

Sections come from ``imagepit_study_record``. Finished lessons, hand-ins and
grades come from the audit log, which keeps each of them with its time.
Nothing here writes to progress, submissions or grades.
"""
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from fastapi import HTTPException, Request
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity
from src.db.courses.chapter_activities import ChapterActivity
from src.db.imagepit_study import (
    StudyDay,
    StudyRecord,
    StudyResult,
    StudySectionVisit,
)
from src.services.imagepit_learning.activity import history, places, work_kinds
from src.services.imagepit_learning.lessons import reader
from src.services.imagepit_learning.models import Graded, Place, Section
from src.services.imagepit_study.access import study_date, study_today
from src.services.usergroups.common import require_person

# ── recording ───────────────────────────────────────────────────────────


async def record_section(request: Request, db: AsyncSession, user, data: StudySectionVisit) -> None:
    """Note that the caller had a section open today, or moved on from it.

    Someone who has not enrolled is previewing: that is no study to record.
    """
    user_id = require_person(user)
    lesson = await reader(request, db, user, data.activity_uuid, check_org=False)
    if not lesson.recordable:
        return
    title = next((item.title for item in lesson.sections if item.section_id and item.section_id == data.section_id), None)
    if title is None:
        raise HTTPException(404, "Section not found")

    names = {
        "course_name": lesson.course_name, "chapter_name": lesson.chapter_name, "activity_name": lesson.name, "title": title,
    }
    key = {
        "user_id": user_id, "activity_uuid": data.activity_uuid,
        "section_id": data.section_id, "study_date": study_today(),
    }
    saved = select(StudyRecord).filter_by(**key)
    record = (await db.execute(saved)).scalars().first()
    if record is None:
        record = StudyRecord(org_id=lesson.org_id, finished=data.finished, **key, **names)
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


async def study_events(
    db: AsyncSession, user_id: int, org_id: int,
) -> tuple[dict[str, date], dict[str, str], dict[str, Work]]:
    log = await history(db, user_id, org_id)
    finished = {e.activity_uuid: study_date(e.completed_at) if e.completed_at else date.min for e in log.completed}
    courses = {e.activity_uuid: e.course_name for e in log.completed}
    work: dict[str, Work] = defaultdict(Work)
    for event in sorted([*log.submitted, *log.graded], key=lambda e: e.at):
        day = study_date(event.at)
        item = work[event.assignment_uuid]
        item.course_name = event.course_name or item.course_name
        if isinstance(event, Graded):
            item.passed[day] = event.passed
            attempt = item.attempts[event.attempt_number]
            attempt.passed = event.passed
            if event.passed:
                attempt.passed_on = attempt.passed_on or day
        else:
            item.submitted.add(day)
    return finished, courses, work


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


@dataclass
class _Log:
    """Results between two days, each with its place in the course."""

    start: date
    end: date
    planned: Mapping[date, set[str]] | None
    places: dict[str, Place]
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
            "course_name": place.course_name, "course_uuid": place.course_uuid,
            "chapter_name": place.chapter_name or "",
            "activity_name": place.name, "activity_uuid": uuid,
        } if place else {"course_uuid": None, "activity_uuid": None}
        result = StudyResult(**{"chapter_name": "", "activity_name": "", **fields, **names}, off_plan=off_plan)
        # Deleted lessons go last.
        order = (0, *place.order, position) if place else (1, result.course_name, uuid, position)
        self.days[day].append((order, result))


def _add_lesson(
    log: _Log, uuid: str, rows: list[StudyRecord], sections: list[Section], done: date | None, course_name: str,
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
    completed, course_names, work = await study_events(db, user_id, org_id)

    log = _Log(start, end, planned, {})
    finished = {uuid for uuid, day in completed.items() if log.covers(day)}
    opened = {uuid for uuid, rows in records.items() if rows[-1].study_date >= start}
    work = {uuid: item for uuid, item in work.items() if any(map(log.covers, item.submitted | item.passed.keys()))}
    kinds = await work_kinds(db, work, org_id)
    log.places = await places(db, org_id, [*finished, *opened, *(uuid for uuid, _ in kinds.values())])

    for uuid in finished | opened:
        sections = [s for s in log.places[uuid].sections if s.section_id] if uuid in finished and uuid in log.places else []
        _add_lesson(log, uuid, records.get(uuid, []), sections, completed.get(uuid), course_names.get(uuid, ""))
    for assignment_uuid, item in work.items():
        uuid, kind = kinds.get(assignment_uuid, (assignment_uuid, "assignment"))
        _add_work(log, uuid, kind, item)
    return {day: [result for _, result in sorted(items, key=lambda item: item[0])] for day, items in log.days.items()}
