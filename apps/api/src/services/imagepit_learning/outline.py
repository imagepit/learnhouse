from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import NamedTuple

from fastapi import HTTPException, Request
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity, ActivityTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter, LockType
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.paths import Path, PathCourse, PathEnrollment
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.usergroup_resources import UserGroupResource
from src.db.usergroups import UserGroup
from src.security.features_utils.plan_check import check_org_plan
from src.security.org_auth import is_org_member
from src.services.courses.drip import (
    DripChapter,
    course_drip_settings,
    drip_states_for_user,
)
from src.services.courses.imagepit_completion import assignment_states
from src.services.courses.locks import batch_accessible_restricted_uuids, is_org_admin
from src.services.folders.folders import _hidden_gated_uuids
from src.services.imagepit_learning import models as m
from src.services.imagepit_learning.activity import work_kinds
from src.services.imagepit_learning.lessons import chapter_lessons
from src.services.paths.paths import get_path, learner_path_progress


async def assigned_groups(db: AsyncSession, path_ids: Collection[int], groups: Collection[int]) -> dict[int, list[int]]:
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
    return {
        path_id: sorted(group_id for group_id, given_uuids in given.items() if uuids <= given_uuids)
        for path_id, uuids in courses.items()
    }


async def enrolled_paths(db: AsyncSession, user_id: int, org_id: int) -> list[Path]:
    try:
        await check_org_plan(org_id, "pro", "Paths", db, feature="paths")
    except HTTPException:
        return []
    return list((await db.execute(
        select(Path).join(PathEnrollment, col(PathEnrollment.path_id) == Path.id)
        .where(PathEnrollment.user_id == user_id, Path.org_id == org_id)
        .order_by(col(PathEnrollment.enrolled_at).desc(), col(Path.id).desc())
    )).scalars().all())


async def enrollments(db: AsyncSession, user_id: int, org_id: int) -> list[m.Enrollment]:
    paths = await enrolled_paths(db, user_id, org_id)
    groups = (await db.exec(select(UserGroup.id).where(UserGroup.org_id == org_id))).all()
    assigned = await assigned_groups(db, [p.id for p in paths], groups)
    return [m.Enrollment(path_uuid=p.path_uuid, name=p.name, group_ids=assigned.get(p.id, [])) for p in paths]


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


async def _outlines(db: AsyncSession, links: list[tuple[PathCourse, Course]]) -> dict[int, list[_Chapter]]:
    """章と公開レッスンを本文なしで順に読む。"""
    selected = {c.id: link.chapter_uuids for link, c in links}
    outlines: dict[int, list[_Chapter]] = defaultdict(list)
    chapters: dict[int, _Chapter] = {}
    for course_id, *fields in (await db.execute(
        select(
            CourseChapter.course_id, Chapter.id, Chapter.chapter_uuid, Chapter.name, Chapter.lock_type,
            Chapter.drip_rule,
        )
        .join(Chapter, (col(Chapter.id) == CourseChapter.chapter_id) & (Chapter.course_id == CourseChapter.course_id))
        .where(col(CourseChapter.course_id).in_(selected), Chapter.org_id == CourseChapter.org_id)
        .order_by(CourseChapter.order, CourseChapter.id)
    )).all():
        chapter = _Chapter(*fields)
        if selected[course_id] is not None and chapter.uuid not in selected[course_id]:
            continue
        if chapter.id not in chapters:
            chapters[chapter.id] = chapter
            outlines[course_id].append(chapter)
    for row in (await db.execute(
        select(
            ChapterActivity.chapter_id, Activity.id, Activity.activity_uuid, Activity.name, Activity.activity_type,
            Activity.lock_type,
        )
        .join(Activity, col(Activity.id) == ChapterActivity.activity_id)
        .join(Chapter, col(Chapter.id) == ChapterActivity.chapter_id)
        .where(Activity.org_id == Chapter.org_id, col(ChapterActivity.chapter_id).in_(chapters), Activity.published == True)  # noqa: E712
        .order_by(ChapterActivity.order, Activity.id)
    )).all():
        lesson = _Lesson(*row)
        chapters[lesson.chapter_id].lessons.append(lesson)
    return outlines


async def _locked(
    db: AsyncSession, courses: list[Course], outlines: dict[int, list[_Chapter]], user_id: int, org_id: int,
) -> set[int]:
    """コース画面の規則で開けないレッスンを求める。"""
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
        # コース全体に権限があっても公開日程は適用する。
        locks = set() if course.course_uuid in granted else restricted
        for chapter in chapters:
            closed = chapter.uuid in locks or (states and chapter.id in states and states[chapter.id].locked)
            locked.update(lesson.id for lesson in chapter.lessons if closed or lesson.uuid in locks)
    return locked


def _state(course_id: int, completed: Collection[int], runs: dict[int, StatusEnum]) -> str:
    if course_id in completed:
        return "completed"
    if course_id not in runs:
        return "not_started"
    paused = runs[course_id] in (StatusEnum.STATUS_PAUSED, StatusEnum.STATUS_CANCELLED)
    return "paused" if paused else "in_progress"


async def path_status(db: AsyncSession, path: Path, user_id: int) -> m.PathStatus:
    org_id = path.org_id
    rows, completed, progress = await learner_path_progress(db, path, user_id)
    runs = dict((await db.execute(
        select(TrailRun.course_id, TrailRun.status)
        .where(TrailRun.user_id == user_id, col(TrailRun.course_id).in_([course.id for _, course in rows]))
    )).all())
    # 必修は開始前から、選択は受講後に含める。
    links = [(link, course) for link, course in rows if course.org_id == org_id and course.published and (link.required or course.id in runs)]
    courses = [course for _, course in links]
    hidden = await _hidden_gated_uuids(
        db, [(course, course.course_uuid) for course in courses], await is_org_member(user_id, org_id, db), user_id,
    )

    outlines = await _outlines(db, links)
    locked = await _locked(db, courses, outlines, user_id, org_id)
    lessons = await chapter_lessons(db, [c.id for chapters in outlines.values() for c in chapters])
    sections = {item.activity_uuid: item.sections for items in lessons.values() for item in items}
    states = await assignment_states(db, [course.id for course in courses], user_id)
    kinds = await work_kinds(db, [a.assignment_uuid for a, _, _ in states], org_id)
    graded = {
        a.activity_id: m.Attempt(assignment_uuid=a.assignment_uuid, kind=kinds[a.assignment_uuid][1],
                                 state=reason or "passed", attempt_number=(sub.attempt_number or 1) if sub else 1,
                                 passed_before=bool(sub and sub.imagepit_passed))
        for a, sub, reason in states
    }
    result = []
    for link, course in links:
        chapters = []
        for chapter in outlines[course.id]:
            items = [
                m.LessonStatus(activity_uuid=item.uuid, name=item.name, locked=item.id in locked,
                               sections=sections[item.uuid], assignment=graded.get(item.id))
                for item in chapter.lessons if item.type != ActivityTypeEnum.TYPE_ASSIGNMENT or item.id in graded
            ]
            chapters.append(m.ChapterStatus(chapter_uuid=chapter.uuid, name=chapter.name, lessons=items))
        result.append(m.CourseStatus(
            course_uuid=course.course_uuid, name=course.name, required=link.required,
            hidden=course.course_uuid in hidden, state=_state(course.id, completed, runs), chapters=chapters,
        ))
    return m.PathStatus(path_uuid=path.path_uuid, name=path.name, progress=progress, courses=result)


async def path_outline(request: Request, db: AsyncSession, user, org_id: int, path_uuid: str) -> m.Outline:
    path = (await db.exec(select(Path).where(Path.path_uuid == path_uuid, Path.org_id == org_id))).first()
    if path is None:
        raise HTTPException(404, "Path not found")
    view = await get_path(request, path_uuid, user, db)
    visible = {item.course_uuid for item in view.courses if not item.course.get("restricted")}
    rows = (await db.execute(
        select(Course, PathCourse)
        .join(PathCourse, col(PathCourse.course_id) == Course.id)
        .where(PathCourse.path_id == path.id, Course.org_id == org_id)
        .order_by(PathCourse.position, PathCourse.id)
    )).all()
    selected = {c.id: link.chapter_uuids for c, link in rows}
    chapters = (await db.execute(
        select(CourseChapter.course_id, Chapter.id, Chapter.chapter_uuid, Chapter.name)
        .join(Chapter, col(Chapter.id) == CourseChapter.chapter_id)
        .where(col(CourseChapter.course_id).in_(selected), Chapter.org_id == org_id,
               Chapter.course_id == CourseChapter.course_id)
        .order_by(CourseChapter.order, CourseChapter.id)
    )).all()
    chapters = [row for row in chapters if selected[row.course_id] is None or row.chapter_uuid in selected[row.course_id]]
    lessons = await chapter_lessons(db, [chapter_id for _, chapter_id, _, _ in chapters])
    by_course = defaultdict(list)
    for course_id, chapter_id, uuid, name in chapters:
        by_course[course_id].append(m.Chapter(chapter_uuid=uuid, name=name, lessons=lessons[chapter_id]))
    return m.Outline(path_uuid=path_uuid, name=path.name, courses=[
        m.Course(course_uuid=c.course_uuid, name=c.name, required=link.required, restricted=c.course_uuid not in visible,
                 chapters=by_course[c.id]) for c, link in rows
    ])


async def materials(db: AsyncSession, query: m.MaterialQuery) -> m.Materials:
    org_id = query.org_id
    courses = await db.exec(select(Course.course_uuid, Course.name)
                            .where(Course.org_id == org_id, col(Course.course_uuid).in_(query.course_uuids)))
    activities = await db.exec(select(Activity.activity_uuid, Activity.name)
                               .where(Activity.org_id == org_id, col(Activity.activity_uuid).in_(query.activity_uuids)))
    numbers = select(
        CourseChapter.chapter_id,
        func.row_number().over(partition_by=CourseChapter.course_id,
                               order_by=(CourseChapter.order, CourseChapter.id)).label("number"),
    ).where(CourseChapter.org_id == org_id).subquery()
    chapters = (await db.execute(
        select(Chapter.id, Chapter.chapter_uuid, Chapter.name, numbers.c.number)
        .outerjoin(numbers, numbers.c.chapter_id == Chapter.id)
        .where(Chapter.org_id == org_id, col(Chapter.chapter_uuid).in_(query.chapter_uuids))
    )).all()
    ids = [row.id for row in chapters]
    lessons = await chapter_lessons(db, ids)
    all_uuids = defaultdict(list)
    for chapter_id, uuid in (await db.execute(
        select(ChapterActivity.chapter_id, Activity.activity_uuid)
        .join(Activity, col(Activity.id) == ChapterActivity.activity_id)
        .where(col(ChapterActivity.chapter_id).in_(ids), Activity.org_id == org_id)
        .order_by(ChapterActivity.order, Activity.id)
    )).all():
        all_uuids[chapter_id].append(uuid)
    return m.Materials(courses=dict(courses.all()), activities=dict(activities.all()), chapters={
        uuid: m.PlannedChapter(name=name, number=number, lessons=lessons[key], activity_uuids=all_uuids[key])
        for key, uuid, name, number in chapters
    })
