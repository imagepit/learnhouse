"""Study plans of a user group: drafting, saving and reading dated chapters.

Everything up to today is history: a saved plan only changes from tomorrow on,
and it can only be deleted before its first day.
"""
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date

from fastapi import HTTPException, Request
from sqlalchemy import delete, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.imagepit_study import (
    MAX_ENTRIES,
    MAX_RANGE_DAYS,
    MAX_SPAN_DAYS,
    StudyChapterOption,
    StudyCourseOption,
    StudyDay,
    StudyDayRead,
    StudyDraftEntry,
    StudyDraftRequest,
    StudyEntryRead,
    StudyHoliday,
    StudyJournal,
    StudyPlan,
    StudyPlanCreate,
    StudyPlanItem,
    StudyPlanRead,
    StudyPlanSummary,
    StudyPlanUpdate,
    StudySchedule,
    StudySection,
)
from src.db.paths import Path, PathCourse
from src.db.usergroups import UserGroup
from src.services.imagepit_study.access import (
    day_state,
    followed_groups,
    membership,
    require_plan_edit,
    require_plan_view,
    study_today,
)
from src.services.imagepit_study.lessons import chapter_sections
from src.services.paths.paths import get_path
from src.services.usergroups.common import load_group, managed_group_ids, require_group_access, require_person


def refuse(status: int, code: str, message: str, day: date | None = None) -> HTTPException:
    detail = {"code": code, "message": message}
    return HTTPException(status, {**detail, "date": day.isoformat()} if day else detail)


def _stale() -> HTTPException:
    return refuse(409, "STUDY_PLAN_CHANGED", "The plan or the training day has changed. Reload and try again.")


def _too_long() -> HTTPException:
    return refuse(422, "STUDY_PLAN_TOO_LONG", "A plan holds up to 1000 entries within three years.")


# ── the learning path's courses and chapters ────────────────────────────


@dataclass
class _Material:
    course: Course
    required: bool
    chapters: list[Chapter]


async def _materials(
    request: Request, db: AsyncSession, user, group: UserGroup, path: Path | None,
    kept_course_ids: Collection[int] = (),
) -> list[_Material]:
    """Courses of the path in order, as far as the caller may see them.

    ``kept_course_ids`` are already in the plan being edited, so a manager can
    move them even without access to the course itself.
    """
    if path is None or path.org_id != group.org_id:
        raise HTTPException(404, "Path not found")
    view = await get_path(request, path.path_uuid, user, db)
    visible = {item.course_uuid for item in view.courses if not item.course.get("restricted")}
    rows = (await db.execute(
        select(Course, PathCourse.required)
        .join(PathCourse, col(PathCourse.course_id) == Course.id)
        .where(PathCourse.path_id == path.id, Course.org_id == group.org_id)
        .order_by(PathCourse.position, PathCourse.id)
    )).all()
    courses = [
        (course, required) for course, required in rows
        if course.course_uuid in visible or course.id in kept_course_ids
    ]
    chapters: dict[int, list[Chapter]] = defaultdict(list)
    for course_id, chapter in (await db.execute(
        select(CourseChapter.course_id, Chapter)
        .join(Chapter, col(Chapter.id) == CourseChapter.chapter_id)
        .where(col(CourseChapter.course_id).in_([course.id for course, _ in courses]))
        .order_by(CourseChapter.order, CourseChapter.id)
    )).all():
        chapters[course_id].append(chapter)
    return [_Material(course, required, chapters[course.id]) for course, required in courses]


async def _path_by_uuid(db: AsyncSession, path_uuid: str) -> Path | None:
    return (await db.execute(select(Path).where(Path.path_uuid == path_uuid))).scalars().first()


async def course_options(
    request: Request, db: AsyncSession, user, group_id: int, path_uuid: str,
) -> list[StudyCourseOption]:
    group = await require_plan_edit(request, db, user, group_id)
    return [
        StudyCourseOption(
            course_uuid=item.course.course_uuid, name=item.course.name, required=item.required,
            chapters=[StudyChapterOption(chapter_uuid=c.chapter_uuid, name=c.name) for c in item.chapters],
        )
        for item in await _materials(request, db, user, group, await _path_by_uuid(db, path_uuid))
    ]


async def section_options(
    request: Request, db: AsyncSession, user, group_id: int, path_uuid: str, chapter_uuid: str,
) -> list[StudySection]:
    group = await require_plan_edit(request, db, user, group_id)
    for item in await _materials(request, db, user, group, await _path_by_uuid(db, path_uuid)):
        for chapter in item.chapters:
            if chapter.chapter_uuid == chapter_uuid:
                return (await chapter_sections(db, [chapter.id]))[chapter.id]
    raise HTTPException(404, "Chapter not found")


async def draft_schedule(
    request: Request, db: AsyncSession, user, group_id: int, data: StudyDraftRequest,
) -> list[StudyDraftEntry]:
    """Lay the chapters out on the study days. Nothing is saved."""
    group = await require_plan_edit(request, db, user, group_id)
    materials = await _materials(request, db, user, group, await _path_by_uuid(db, data.path_uuid))
    electives = set(data.elective_uuids)
    if not electives <= {item.course.course_uuid for item in materials}:
        raise refuse(422, "STUDY_MATERIAL_UNAVAILABLE", "Choose electives from the learning path.")
    lessons = [
        (item.course, chapter)
        for item in materials if item.required or item.course.course_uuid in electives
        for chapter in item.chapters
        for _ in range(data.days_per_chapter)
    ]
    if not lessons:
        raise refuse(422, "STUDY_PLAN_EMPTY", "The selected courses have no chapters.")
    if len(lessons) > MAX_ENTRIES:
        raise _too_long()
    closed = {holiday.date for holiday in data.holidays}
    first = data.start_date.toordinal()
    span = (date.fromordinal(day) for day in range(first, min(first + MAX_SPAN_DAYS, date.max.toordinal() + 1)))
    days = [day for day in span if day.weekday() in data.weekdays and day not in closed][:len(lessons)]
    if len(days) < len(lessons):
        raise _too_long()
    return [
        StudyDraftEntry(
            date=day, course_uuid=course.course_uuid, course_name=course.name,
            chapter_uuid=chapter.chapter_uuid, chapter_name=chapter.name,
        )
        for day, (course, chapter) in zip(days, lessons)
    ]


# ── saving ──────────────────────────────────────────────────────────────


def _holidays(schedule: StudySchedule) -> list[dict]:
    by_date = {holiday.date: holiday for holiday in schedule.holidays}
    for entry in schedule.entries:
        if entry.date in by_date:
            raise refuse(422, "STUDY_HOLIDAY_CONFLICT", "A day off cannot have entries.", entry.date)
    return [by_date[day].model_dump(mode="json") for day in sorted(by_date)]


async def _rows(
    db: AsyncSession, plan_id: int, schedule: StudySchedule, materials: list[_Material],
    saved: Collection[StudyDay] = (),
) -> list[StudyDay]:
    chapters = {
        (item.course.course_uuid, chapter.chapter_uuid): (item.course, chapter)
        for item in materials for chapter in item.chapters
    }
    for entry in schedule.entries:
        if (entry.course_uuid, entry.chapter_uuid) not in chapters:
            raise refuse(422, "STUDY_MATERIAL_UNAVAILABLE", "The chapter is not in the learning path.", entry.date)
    # A heading edited since the last save must not block changes to other days.
    known = {
        (row.chapter_id, item["activity_uuid"], item["section_id"]): item
        for row in saved for item in row.sections
    }
    split = {chapters[e.course_uuid, e.chapter_uuid][1].id for e in schedule.entries if e.sections}
    for chapter_id, sections in (await chapter_sections(db, split)).items():
        for item in sections:
            known[chapter_id, item.activity_uuid, item.section_id] = item.model_dump(exclude={"missing"})

    rows: list[StudyDay] = []
    for position, entry in enumerate(schedule.entries):
        course, chapter = chapters[entry.course_uuid, entry.chapter_uuid]
        refs = dict.fromkeys((chapter.id, ref.activity_uuid, ref.section_id) for ref in entry.sections)
        if not refs.keys() <= known.keys():
            raise refuse(422, "STUDY_SECTION_UNAVAILABLE", "The section is not in the chapter.", entry.date)
        rows.append(StudyDay(
            plan_id=plan_id, study_date=entry.date, position=position,
            course_id=course.id, chapter_id=chapter.id, course_name=course.name, chapter_name=chapter.name,
            theme=entry.theme, sections=[known[ref] for ref in refs],
        ))
    return rows


def _check_span(days: Collection[date]) -> None:
    if not days:
        raise refuse(422, "STUDY_PLAN_EMPTY", "A plan needs at least one study day.")
    if (max(days) - min(days)).days >= MAX_SPAN_DAYS:
        raise _too_long()


async def create_plan(
    request: Request, db: AsyncSession, user, group_id: int, data: StudyPlanCreate,
) -> StudyPlanSummary:
    group = await require_plan_edit(request, db, user, group_id)
    path = await _path_by_uuid(db, data.path_uuid)
    materials = await _materials(request, db, user, group, path)
    _check_span([entry.date for entry in data.schedule.entries])
    plan = StudyPlan(
        org_id=group.org_id, usergroup_id=group.id, path_id=path.id,
        name=data.name, holidays=_holidays(data.schedule),
    )
    db.add(plan)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise refuse(409, "STUDY_PLAN_EXISTS", "This group already has a plan for the learning path.")
    plan_id = plan.id
    db.add_all(await _rows(db, plan_id, data.schedule, materials))
    await db.commit()
    return (await _summaries(db, StudyPlan.id == plan_id))[0]


async def _load_plan(db: AsyncSession, plan_id: int) -> StudyPlan:
    plan = await db.get(StudyPlan, plan_id)
    if plan is None:
        raise HTTPException(404, "Study plan not found")
    return plan


async def update_plan(
    request: Request, db: AsyncSession, user, plan_id: int, data: StudyPlanUpdate,
) -> StudyPlanSummary:
    plan = await _load_plan(db, plan_id)
    group = await require_plan_edit(request, db, user, plan.usergroup_id)
    today = study_today()
    if data.version != plan.version or data.today != today:
        raise _stale()
    values = {"name": data.name, "version": data.version + 1}
    rows: list[StudyDay] = []
    if data.schedule:
        changed = [item.date for item in (*data.schedule.entries, *data.schedule.holidays)]
        if changed and min(changed) <= today:
            raise refuse(422, "STUDY_DAY_STARTED", "Only days after today can change.", min(changed))
        saved = (await db.execute(select(StudyDay).where(StudyDay.plan_id == plan_id))).scalars().all()
        _check_span([row.study_date for row in saved if row.study_date <= today]
                    + [entry.date for entry in data.schedule.entries])
        started = [item for item in plan.holidays if date.fromisoformat(item["date"]) <= today]
        values["holidays"] = started + _holidays(data.schedule)
        materials = await _materials(
            request, db, user, group, await db.get(Path, plan.path_id), {row.course_id for row in saved},
        )
        rows = await _rows(db, plan_id, data.schedule, materials, saved)

    # The version test in the UPDATE itself decides between simultaneous saves.
    result = await db.execute(
        update(StudyPlan).where(StudyPlan.id == plan_id, StudyPlan.version == data.version).values(**values)
    )
    if result.rowcount != 1:
        await db.rollback()
        raise _stale()
    if data.schedule:
        await db.execute(delete(StudyDay).where(StudyDay.plan_id == plan_id, StudyDay.study_date > today))
        db.add_all(rows)
    await db.commit()
    return (await _summaries(db, StudyPlan.id == plan_id))[0]


async def delete_plan(request: Request, db: AsyncSession, user, plan_id: int, version: int) -> None:
    plan = await _load_plan(db, plan_id)
    await require_plan_edit(request, db, user, plan.usergroup_id)
    summary = (await _summaries(db, StudyPlan.id == plan_id))[0]
    if summary.first_date <= summary.today:
        raise refuse(409, "STUDY_PLAN_STARTED", "A plan cannot be deleted once it has started.")
    result = await db.execute(delete(StudyPlan).where(StudyPlan.id == plan_id, StudyPlan.version == version))
    if result.rowcount != 1:
        await db.rollback()
        raise _stale()
    await db.commit()


# ── reading ─────────────────────────────────────────────────────────────


async def _summaries(db: AsyncSession, *where) -> list[StudyPlanSummary]:
    first, last = func.min(StudyDay.study_date), func.max(StudyDay.study_date)
    today = study_today()
    return [
        StudyPlanSummary(
            id=plan_id, name=name, version=version, path_uuid=path_uuid, path_name=path_name,
            first_date=first_date, last_date=last_date, today=today,
        )
        for plan_id, name, version, path_uuid, path_name, first_date, last_date in (await db.execute(
            select(StudyPlan.id, StudyPlan.name, StudyPlan.version, Path.path_uuid, Path.name, first, last)
            .join(Path, col(Path.id) == StudyPlan.path_id)
            .join(StudyDay, col(StudyDay.plan_id) == StudyPlan.id)
            .where(*where)
            .group_by(StudyPlan.id, StudyPlan.name, StudyPlan.version, Path.path_uuid, Path.name)
            .order_by(first, StudyPlan.id)
        )).all()
    ]


async def _written_plans(db: AsyncSession, *where) -> list[StudyPlanItem]:
    """Plans known only from what was written for them, under the name they last had."""
    rows = (await db.execute(
        select(StudyJournal.plan_ref, StudyJournal.plan_name, StudyJournal.study_date)
        .where(*where).order_by(StudyJournal.updated_at, StudyJournal.id)
    )).all()
    names = {plan_id: name for plan_id, name, _ in rows}
    days: dict[int, list[date]] = defaultdict(list)
    for plan_id, _, day in rows:
        days[plan_id].append(day)
    today = study_today()
    return [
        StudyPlanItem(id=plan_id, name=names[plan_id], first_date=min(dates), last_date=max(dates),
                      today=today, closed=True)
        for plan_id, dates in sorted(days.items(), key=lambda item: min(item[1]))
    ]


async def list_my_plans(db: AsyncSession, user, org_id: int) -> list[StudyPlanItem]:
    """Plans of the groups the caller belongs to right now, then closed ones they wrote for."""
    user_id = require_person(user)
    current = await _summaries(
        db, StudyPlan.org_id == org_id, col(StudyPlan.usergroup_id).in_(membership(user_id)),
    )
    return [StudyPlanItem(**plan.model_dump()) for plan in current] + await _written_plans(
        db, StudyJournal.user_id == user_id, StudyJournal.org_id == org_id,
        col(StudyJournal.plan_ref).not_in([plan.id for plan in current]),
    )


async def list_learner_plans(
    request: Request, db: AsyncSession, user, learner_id: int, org_id: int,
) -> list[StudyPlanItem]:
    """The plans on which the caller may follow a learner.

    Admins also get the plans a learner shared something on before leaving
    the group, or before the plan was gone.
    """
    groups = await followed_groups(request, db, user, learner_id, org_id)
    shared = (StudyJournal.user_id == learner_id, col(StudyJournal.shared).is_not(None))
    if groups is None:
        reach = or_(
            col(StudyPlan.usergroup_id).in_(membership(learner_id)),
            col(StudyPlan.id).in_(select(StudyJournal.plan_id).where(*shared)),
        )
    else:
        reach = col(StudyPlan.usergroup_id).in_(groups)
        groups &= await managed_group_ids(db, require_person(user), org_id, "members")
    current = await _summaries(db, StudyPlan.org_id == org_id, reach)
    owners = dict((await db.execute(
        select(StudyPlan.id, StudyPlan.usergroup_id).where(col(StudyPlan.id).in_([plan.id for plan in current]))
    )).all())
    items = [
        StudyPlanItem(
            **plan.model_dump(),
            edit_group_id=owners[plan.id] if groups is None or owners[plan.id] in groups else None,
        )
        for plan in current
    ]
    if groups is None:
        items += await _written_plans(
            db, *shared, StudyJournal.org_id == org_id, col(StudyJournal.plan_id).is_(None),
        )
    return items


async def list_group_plans(request: Request, db: AsyncSession, user, group_id: int) -> list[StudyPlanSummary]:
    require_person(user)
    group = await load_group(db, group_id)
    await require_group_access(request, db, user, group, "progress")
    return await _summaries(db, StudyPlan.usergroup_id == group.id)


async def _chapter_numbers(db: AsyncSession, course_ids: Collection[int]) -> dict[int, int]:
    numbers: dict[int, int] = {}
    counts: dict[int, int] = defaultdict(int)
    for course_id, chapter_id in (await db.execute(
        select(CourseChapter.course_id, CourseChapter.chapter_id)
        .where(col(CourseChapter.course_id).in_(course_ids))
        .order_by(CourseChapter.order, CourseChapter.id)
    )).all():
        counts[course_id] += 1
        numbers[chapter_id] = counts[course_id]
    return numbers


def check_range(start: date, end: date) -> None:
    if not 0 <= (end - start).days < MAX_RANGE_DAYS:
        raise refuse(422, "STUDY_RANGE_INVALID", "Ask for up to six weeks at a time.")


async def read_plan(
    request: Request, db: AsyncSession, user, plan_id: int, start: date, end: date,
) -> StudyPlanRead:
    plan = await _load_plan(db, plan_id)
    await require_plan_view(request, db, user, plan)
    check_range(start, end)
    rows = (await db.execute(
        select(StudyDay, Course.course_uuid, Course.name, Chapter.chapter_uuid, Chapter.name)
        .outerjoin(Course, col(Course.id) == StudyDay.course_id)
        .outerjoin(Chapter, col(Chapter.id) == StudyDay.chapter_id)
        .where(StudyDay.plan_id == plan_id, StudyDay.study_date >= start, StudyDay.study_date <= end)
        .order_by(StudyDay.study_date, StudyDay.position)
    )).all()
    entries = [row[0] for row in rows]
    numbers = await _chapter_numbers(db, {entry.course_id for entry in entries if entry.course_id})
    whole = await chapter_sections(db, {e.chapter_id for e in entries if e.chapter_id and not e.sections})
    lessons = dict((await db.execute(select(Activity.activity_uuid, Activity.name).where(
        col(Activity.activity_uuid).in_({item["activity_uuid"] for entry in entries for item in entry.sections})
    ))).all())

    def sections(entry: StudyDay) -> list[StudySection]:
        if not entry.sections:
            return whole.get(entry.chapter_id, [])
        return [
            StudySection(**{
                **item,
                "activity_name": lessons.get(item["activity_uuid"], item["activity_name"]),
                "missing": item["activity_uuid"] not in lessons,
            })
            for item in entry.sections
        ]

    courses = (await db.execute(
        select(Course.course_uuid).join(StudyDay, col(StudyDay.course_id) == Course.id)
        .where(StudyDay.plan_id == plan_id).group_by(Course.id, Course.course_uuid)
        .order_by(func.min(StudyDay.study_date), func.min(StudyDay.position))
    )).scalars().all()
    summary = (await _summaries(db, StudyPlan.id == plan_id))[0]
    days: dict[date, list[StudyEntryRead]] = defaultdict(list)
    for entry, course_uuid, course_name, chapter_uuid, chapter_name in rows:
        days[entry.study_date].append(StudyEntryRead(
            course_uuid=course_uuid, course_name=course_name or entry.course_name,
            chapter_uuid=chapter_uuid, chapter_name=chapter_name or entry.chapter_name,
            chapter_number=numbers.get(entry.chapter_id), theme=entry.theme,
            whole_chapter=not entry.sections, sections=sections(entry),
        ))
    holidays = [StudyHoliday(**item) for item in plan.holidays]
    return StudyPlanRead(
        **summary.model_dump(), start=start, end=end, course_uuids=courses,
        holidays=[holiday for holiday in holidays if start <= holiday.date <= end],
        days=[
            StudyDayRead(date=day, state=day_state(day, summary.today), entries=items)
            for day, items in days.items()
        ],
    )
