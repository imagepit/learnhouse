"""成績表と企業別帳票の共通の読み取り。"""

from collections.abc import Collection

from fastapi import HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.assignments import (
    Assignment,
    AssignmentTask,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
)
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CompletionPolicy, CompletionResult
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.trail_steps import TrailStep
from src.db.user_organizations import UserOrganization
from src.db.usergroup_resources import UserGroupResource
from src.db.usergroup_user import UserGroupUser
from src.db.usergroups import UserGroup
from src.db.users import PublicUser, User
from src.security.rbac import AccessAction, check_resource_access
from src.services.courses.activities.assignments import saved_assignment_grade
from src.services.courses.courses import get_course_user_rights
from src.services.courses.imagepit_completion import (
    completion_results,
    get_policy,
    submission_order,
)
from src.services.imagepit_learning import models as m


class GradebookChapter(BaseModel):
    id: int
    name: str


class GradebookAssignment(BaseModel):
    assignment_uuid: str
    title: str
    chapter_id: int | None
    max_grade: int
    ungraded: bool


class GradebookResult(BaseModel):
    assignment_uuid: str
    status: AssignmentUserSubmissionStatus
    display_grade: str | None = None


class GradebookLearner(BaseModel):
    user_id: int
    username: str
    results: list[GradebookResult]
    completion: CompletionResult | None = None


class CourseGradebook(BaseModel):
    chapters: list[GradebookChapter]
    assignments: list[GradebookAssignment]
    learners: list[GradebookLearner]
    completion_policy: CompletionPolicy


async def require_grading(
    request: Request, course_uuid: str, current_user: PublicUser, db: AsyncSession
) -> None:
    if not isinstance(current_user, PublicUser) or current_user.id <= 0:
        raise HTTPException(status_code=403, detail="Grading access required")

    await check_resource_access(request, db, current_user, course_uuid, AccessAction.UPDATE)
    rights = await get_course_user_rights(request, course_uuid, current_user, db)
    if not rights["permissions"]["grade_assignments"]:
        raise HTTPException(status_code=403, detail="Grading access required")


async def read_course_gradebook(
    course: Course, db: AsyncSession, *, user_ids: Collection[int] | None = None,
) -> CourseGradebook:
    active_runs = _active_runs(course)
    enrolled = select(active_runs.c.user_id)
    if user_ids is not None:
        enrolled = enrolled.where(active_runs.c.user_id.in_(user_ids))
    users = (await db.exec(
        select(User.id, User.username)
        .where(col(User.id).in_(enrolled))
        .order_by(User.username, User.id)
    )).all()
    policy = await get_policy(db, course)
    completions = (
        await completion_results(db, ((course.id, user_id) for user_id, _ in users))
        if policy.required_assignment_uuids else {}
    )
    learners = {
        user_id: GradebookLearner(
            user_id=user_id, username=username, results=[],
            completion=completions.get((course.id, user_id)),
        )
        for user_id, username in users
    }

    assignments = (await db.exec(
        select(Assignment)
        .where(Assignment.course_id == course.id, Assignment.org_id == course.org_id)
        .order_by(Assignment.id)
    )).all()
    by_id = {assignment.id: assignment for assignment in assignments}

    chapter_rows = (await db.exec(
        select(Chapter.id, Chapter.name, ChapterActivity.activity_id)
        .join_from(CourseChapter, Chapter, col(Chapter.id) == col(CourseChapter.chapter_id))
        .outerjoin(
            ChapterActivity,
            (col(ChapterActivity.chapter_id) == col(Chapter.id))
            & (col(ChapterActivity.course_id) == course.id)
            & (col(ChapterActivity.org_id) == course.org_id),
        )
        .where(
            CourseChapter.course_id == course.id,
            CourseChapter.org_id == course.org_id,
            Chapter.org_id == course.org_id,
        )
        .order_by(col(CourseChapter.order), col(Chapter.id))
    )).all()
    chapters: dict[int, GradebookChapter] = {}
    chapter_by_activity: dict[int, int] = {}
    for chapter_id, name, activity_id in chapter_rows:
        chapters.setdefault(chapter_id, GradebookChapter(id=chapter_id, name=name))
        if activity_id is not None:
            chapter_by_activity.setdefault(activity_id, chapter_id)

    maxima = dict((await db.exec(
        select(AssignmentTask.assignment_id, func.sum(AssignmentTask.max_grade_value))
        .where(col(AssignmentTask.assignment_id).in_(by_id))
        .group_by(col(AssignmentTask.assignment_id))
    )).all())

    submissions = (await db.exec(
        select(AssignmentUserSubmission)
        .where(
            col(AssignmentUserSubmission.assignment_id).in_(by_id),
            col(AssignmentUserSubmission.user_id).in_(enrolled),
        )
        .order_by(*submission_order())
    )).all()
    seen: set[tuple[int, int]] = set()
    for submission in submissions:
        key = (submission.user_id, submission.assignment_id)
        if key in seen or submission.user_id not in learners:
            continue
        seen.add(key)
        assignment = by_id[submission.assignment_id]
        display_grade = None
        if not assignment.ungraded and submission.submission_status == AssignmentUserSubmissionStatus.GRADED:
            grade = saved_assignment_grade(submission, assignment, maxima.get(assignment.id) or 0)
            points = f"{grade['grade']}/{grade['max_grade']}"
            display_grade = (
                points if grade["grading_type"] == "NUMERIC"
                else f"{grade['display_grade']} ({points})"
            )
        learners[submission.user_id].results.append(GradebookResult(
            assignment_uuid=assignment.assignment_uuid,
            status=submission.submission_status,
            display_grade=display_grade,
        ))

    return CourseGradebook(
        chapters=list(chapters.values()),
        assignments=[
            GradebookAssignment(
                assignment_uuid=assignment.assignment_uuid,
                title=assignment.title,
                chapter_id=chapter_by_activity.get(
                    assignment.activity_id,
                    assignment.chapter_id if assignment.chapter_id in chapters else None,
                ),
                max_grade=maxima.get(assignment.id) or 0,
                ungraded=bool(assignment.ungraded),
            )
            for assignment in assignments
        ],
        learners=list(learners.values()),
        completion_policy=policy,
    )


async def linked_groups(course: Course, db: AsyncSession):
    linked_groups = select(UserGroupResource.usergroup_id).where(
        UserGroupResource.org_id == course.org_id,
        UserGroupResource.resource_uuid == course.course_uuid,
    )
    groups = (await db.exec(
        select(UserGroup.id, UserGroup.name)
        .where(UserGroup.org_id == course.org_id, col(UserGroup.id).in_(linked_groups))
        .order_by(UserGroup.name, UserGroup.id)
    )).all()
    return groups


def _active_runs(course: Course):
    members = select(UserOrganization.user_id).where(UserOrganization.org_id == course.org_id)
    return select(TrailRun.id, TrailRun.user_id).where(
        TrailRun.course_id == course.id,
        TrailRun.org_id == course.org_id,
        TrailRun.status != StatusEnum.STATUS_CANCELLED,
        col(TrailRun.user_id).in_(members),
    ).subquery()


async def report_members(course: Course, db: AsyncSession, group_ids: Collection[int]):
    active_runs = _active_runs(course)
    return (await db.exec(
        select(UserGroupUser.user_id, UserGroupUser.usergroup_id).where(
            UserGroupUser.org_id == course.org_id,
            col(UserGroupUser.usergroup_id).in_(group_ids),
            col(UserGroupUser.user_id).in_(select(active_runs.c.user_id)),
        ).distinct()
    )).all()


async def report_progress(course: Course, db: AsyncSession, selected_ids: Collection[int]):
    active_runs = _active_runs(course)
    course_activities = select(ChapterActivity.activity_id).where(
        ChapterActivity.course_id == course.id,
        ChapterActivity.org_id == course.org_id,
    ).distinct()
    total = (await db.exec(select(func.count()).select_from(course_activities.subquery()))).one()
    completed = dict((await db.exec(
        select(TrailStep.user_id, func.count(col(TrailStep.activity_id).distinct()))
        .where(
            TrailStep.course_id == course.id,
            TrailStep.org_id == course.org_id,
            col(TrailStep.complete).is_(True),
            col(TrailStep.trailrun_id).in_(select(active_runs.c.id)),
            col(TrailStep.user_id).in_(selected_ids),
            col(TrailStep.activity_id).in_(course_activities),
        )
        .group_by(col(TrailStep.user_id))
    )).all())
    names = (await db.exec(
        select(User.id, User.first_name, User.last_name).where(col(User.id).in_(selected_ids))
    )).all()
    return total, completed, names


async def gradebook(request: Request, course_uuid: str, user: PublicUser, db: AsyncSession) -> m.Gradebook:
    course = (await db.exec(select(Course).where(Course.course_uuid == course_uuid))).first()
    if course is None:
        raise HTTPException(404, "Course not found")
    await require_grading(request, course_uuid, user, db)
    book = await read_course_gradebook(course, db)
    ids = {learner.user_id for learner in book.learners}
    total, completed, names = await report_progress(course, db, ids)
    by_id = {user_id: (first, last) for user_id, first, last in names}
    groups = {key: m.Cohort(id=key, name=name, user_ids=[]) for key, name in await linked_groups(course, db)}
    for user_id, group_id in await report_members(course, db, list(groups)):
        if user_id in ids:
            groups[group_id].user_ids.append(user_id)
    return m.Gradebook(
        org_id=course.org_id, course_uuid=course.course_uuid, name=course.name, chapters=book.chapters,
        assignments=book.assignments, required_assignment_uuids=book.completion_policy.required_assignment_uuids,
        total_activities=total, groups=list(groups.values()),
        learners=[
            m.Grades(user_id=item.user_id, username=item.username, first_name=by_id[item.user_id][0],
                     last_name=by_id[item.user_id][1], completed_activities=completed.get(item.user_id, 0),
                     results=item.results, completion=item.completion)
            for item in book.learners
        ],
    )
