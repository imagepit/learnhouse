"""学習パスの章の選択。全章は None、選んだ章がすべて消えた場合は空集合。"""

from collections import defaultdict
from collections.abc import Collection

from fastapi import HTTPException
from sqlalchemy import tuple_
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.paths import Path, PathCourse, PathCourseInput, PathEnrollment
from src.db.trail_steps import TrailStep


def _chapters():
    # 並び順の表に古い行が残っていても、移動した章を元のコースに含めない。
    return (
        select(Chapter)
        .join(CourseChapter, col(CourseChapter.chapter_id) == Chapter.id)
        .where(Chapter.course_id == CourseChapter.course_id, Chapter.org_id == CourseChapter.org_id)
        .order_by(CourseChapter.order, CourseChapter.id)
    )


async def ordered_chapters(db: AsyncSession, course_ids: Collection[int]) -> dict[int, list[Chapter]]:
    chapters = {cid: [] for cid in course_ids}
    if course_ids:
        statement = _chapters().where(col(Chapter.course_id).in_(course_ids)).execution_options(populate_existing=True)
        for chapter in (await db.exec(statement)).unique():
            chapters[chapter.course_id].append(chapter)
    return chapters


def validate_selection(chapters: list[Chapter], uuids: list[str]) -> None:
    if not uuids or len(set(uuids)) != len(uuids):
        raise HTTPException(400, "使う章を重複なく1つ以上選んでください。")
    if set(uuids) - {ch.chapter_uuid for ch in chapters}:
        raise HTTPException(400, "このコースにない章が含まれています。")
    for chapter in chapters:
        rule = chapter.drip_rule or {}
        if rule.get("require_previous") or rule.get("require_chapters"):
            raise HTTPException(400, "ほかの章の完了が公開条件になっているコースでは章を選べません。")


async def validate_path_courses(db: AsyncSession, courses: dict[str, Course], items: list[PathCourseInput]) -> None:
    selections = {courses[item.course_uuid].id: item.chapter_uuids for item in items if item.chapter_uuids is not None}
    if not selections:
        return
    # 公開条件の保存と同じコースをロックし、同時に設定されるのを防ぐ。
    await db.exec(select(Course.id).where(col(Course.id).in_(selections)).order_by(Course.id).with_for_update())
    chapters = await ordered_chapters(db, selections.keys())
    for cid, uuids in selections.items():
        validate_selection(chapters[cid], uuids)


async def check_drip_allowed(db: AsyncSession, course_id: int) -> None:
    await db.exec(select(Course.id).where(Course.id == course_id).with_for_update())
    selected = await db.exec(
        select(PathCourse.id).where(PathCourse.course_id == course_id, col(PathCourse.chapter_uuids).is_not(None))
    )
    if selected.first() is not None:
        raise HTTPException(400, "学習パスで使う章を選んでいるため、ほかの章の完了を公開条件にできません。")


async def learner_selections(db: AsyncSession, user_id: int, course_ids: Collection[int]) -> dict[int, set[str]]:
    """受講中の公開パスの和。全章のコースは辞書に入れない。"""
    rows = await db.exec(
        select(PathCourse.course_id, PathCourse.chapter_uuids)
        .join(Path, col(Path.id) == PathCourse.path_id)
        .join(PathEnrollment, col(PathEnrollment.path_id) == Path.id)
        .where(PathEnrollment.user_id == user_id, col(Path.published).is_(True),
               col(PathCourse.course_id).in_(course_ids))
    )
    selected = defaultdict(set)
    whole = set()
    for course_id, uuids in rows:
        if uuids is None:
            whole.add(course_id)
        else:
            selected[course_id].update(uuids)
    return {cid: uuids for cid, uuids in selected.items() if cid not in whole}


def selected_lessons(selections: dict[int, Collection[str]]):
    """選んだ章のうち、今もそのコースにある章の公開レッスン。"""
    return (
        select(ChapterActivity.course_id, ChapterActivity.activity_id)
        .join(Chapter, col(Chapter.id) == ChapterActivity.chapter_id)
        .join(CourseChapter, col(CourseChapter.chapter_id) == Chapter.id)
        .join(Activity, col(Activity.id) == ChapterActivity.activity_id)
        .where(
            CourseChapter.course_id == Chapter.course_id,
            ChapterActivity.course_id == Chapter.course_id,
            col(Activity.published).is_(True),
            tuple_(Chapter.course_id, Chapter.chapter_uuid).in_(
                [(cid, uuid) for cid, uuids in selections.items() for uuid in uuids]
            ),
        )
    )


async def lesson_ids(db: AsyncSession, selections: dict[int, Collection[str]]) -> dict[int, set[int]]:
    ids = {cid: set() for cid in selections}
    if selections:
        for cid, aid in await db.exec(selected_lessons(selections)):
            ids[cid].add(aid)
    return ids


async def progress(db: AsyncSession, user_id: int, selections: dict[int, Collection[str]]) -> dict[int, tuple[int, int]]:
    # 同じレッスンが複数の章にある場合も、完了数と総数の両方で1件に数える。
    lessons = selected_lessons(selections).subquery()
    counts = {cid: (0, 0) for cid in selections}
    rows = await db.exec(
        select(lessons.c.course_id, func.count(func.distinct(TrailStep.activity_id)),
               func.count(func.distinct(lessons.c.activity_id)))
        .outerjoin(TrailStep, (TrailStep.course_id == lessons.c.course_id)
                   & (TrailStep.activity_id == lessons.c.activity_id)
                   & (TrailStep.user_id == user_id) & col(TrailStep.complete).is_(True))
        .group_by(lessons.c.course_id)
    )
    counts.update({cid: (done, total) for cid, done, total in rows})
    return counts


async def path_results(db: AsyncSession, rows: list[tuple[PathCourse, Course]], user_id: int):
    """コース単位の必須課題は全章を使うコースにだけ適用する。"""
    from src.services.courses.imagepit_completion import completion_results

    selected = {c.id: pc.chapter_uuids for pc, c in rows if pc.chapter_uuids is not None}
    results = await completion_results(db, ((c.id, user_id) for _, c in rows if c.id not in selected))
    return results, selected


async def list_completed(
    db: AsyncSession, user_id: int, rows_by_path: dict[int, list[tuple[PathCourse, Course]]],
) -> dict[int, set[int]]:
    """一覧では選んだ章の教材を一度に調べ、パスごとに修了を判定する。"""
    from src.services.courses.certifications import failed_assignment_activities

    links = [pc for rows in rows_by_path.values() for pc, _ in rows if pc.chapter_uuids is not None]
    if not links:
        return {}
    selected = defaultdict(set)
    for pc in links:
        selected[pc.course_id].update(pc.chapter_uuids)
    selections = {cid: list(uuids) for cid, uuids in selected.items()}
    failed = await failed_assignment_activities(user_id, set(selections), db, selected=selections)
    lessons = selected_lessons(selections).add_columns(Chapter.chapter_uuid).subquery()
    rows = await db.exec(
        select(lessons.c.course_id, lessons.c.chapter_uuid, lessons.c.activity_id, TrailStep.activity_id)
        .outerjoin(TrailStep, (TrailStep.course_id == lessons.c.course_id)
                   & (TrailStep.activity_id == lessons.c.activity_id)
                   & (TrailStep.user_id == user_id) & col(TrailStep.complete).is_(True))
    )
    present, incomplete = set(), set()
    for cid, uuid, aid, done in rows:
        present.add((cid, uuid))
        if done is None or (cid, aid) in failed:
            incomplete.add((cid, uuid))
    completed = defaultdict(set)
    for pc in links:
        chapters = {(pc.course_id, uuid) for uuid in pc.chapter_uuids}
        if chapters & present and not chapters & incomplete:
            completed[pc.path_id].add(pc.course_id)
    return completed
