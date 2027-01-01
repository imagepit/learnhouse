"""IMAGEPIT course requirements. An absent rule keeps upstream completion semantics."""

import logging
from collections.abc import Iterable
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import tuple_, update
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity, ActivityTypeEnum
from src.db.courses.assignments import (
    Assignment, AssignmentTask, AssignmentUserSubmission as Submission,
    AssignmentUserSubmissionStatus as SubmissionStatus,
)
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import (
    CompletionPolicy, CompletionReason, CompletionResult, CourseCompletionRule as Rule,
)
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.trail_steps import TrailStep
from src.db.user_audit_events import UserAuditEventType
from src.db.users import User
from src.services.analytics import events as analytics_events
from src.services.analytics.analytics import track
from src.services.audit.audit import record_audit_event
from src.services.notifications.emit import emit
from src.services.notifications.events import course_path
from src.services.webhooks.dispatch import dispatch_webhooks

logger = logging.getLogger(__name__)
Pair = tuple[int, int]  # course_id or assignment_id, user_id


def submission_order():
    """Keep legacy duplicates deterministic across reports, certificates and completion."""
    return (
        func.coalesce(col(Submission.attempt_number), 1).desc(),
        col(Submission.update_date).desc().nulls_last(),
        col(Submission.id).desc(),
    )


async def _lock_course(db: AsyncSession, course_id: int) -> None:
    # Also serializes the first insert when there is no rule row to lock yet.
    await db.execute(select(Course.id).where(Course.id == course_id).with_for_update(key_share=True))


async def _rule(db: AsyncSession, course_id: int) -> Rule | None:
    return (await db.execute(select(Rule).where(Rule.course_id == course_id)
                             .execution_options(populate_existing=True))).scalar_one_or_none()


async def configured(db: AsyncSession, course_id: int) -> bool:
    rule = await _rule(db, course_id)
    return bool(rule and rule.required_assignment_uuids)


async def lock_enrollment(db: AsyncSession, course_id: int) -> None:
    """Freeze the choice, even an empty one. Removing the last learner cannot thaw it."""
    if (await db.execute(select(Rule.locked_at).where(Rule.course_id == course_id))).scalar_one_or_none():
        return
    await _lock_course(db, course_id)
    rule = await _rule(db, course_id)
    if rule is None:
        rule = Rule(course_id=course_id, required_assignment_uuids=[])
    if not rule.locked_at:
        rule.locked_at = datetime.now(timezone.utc)
        db.add(rule)
        await db.flush()


async def _locked(db: AsyncSession, course_id: int, rule: Rule | None) -> bool:
    if rule and rule.locked_at:
        return True
    # Pre-migration courses have no rule. Check history without rewriting their data.
    registrations = select(TrailRun.id).where(TrailRun.course_id == course_id)
    submissions = select(Submission.id).join(Assignment, Assignment.id == Submission.assignment_id).where(
        Assignment.course_id == course_id,
    )
    return bool((await db.execute(select(registrations.exists() | submissions.exists()))).scalar_one())


async def _assignments(db: AsyncSession, course_ids: set[int]):
    """Current published links only. Keep the live maximum separate from the saved grade."""
    points = (
        select(AssignmentTask.assignment_id, func.sum(AssignmentTask.max_grade_value).label("points"))
        .where(col(AssignmentTask.course_id).in_(course_ids))
        .group_by(AssignmentTask.assignment_id).subquery()
    )
    rows = (await db.execute(
        select(Assignment, func.coalesce(points.c.points, 0))
        .join(Course, Course.id == Assignment.course_id)
        .join(Activity, Activity.id == Assignment.activity_id)
        .join(ChapterActivity, ChapterActivity.activity_id == Activity.id)
        .join(CourseChapter, CourseChapter.chapter_id == ChapterActivity.chapter_id)
        .outerjoin(points, points.c.assignment_id == Assignment.id)
        .where(
            col(Assignment.course_id).in_(course_ids),
            Assignment.org_id == Course.org_id, Assignment.published == True,  # noqa: E712
            col(Assignment.ungraded).is_not(True),
            Activity.org_id == Course.org_id, Activity.course_id == Course.id,
            Activity.activity_type == ActivityTypeEnum.TYPE_ASSIGNMENT,
            Activity.published == True,  # noqa: E712
            ChapterActivity.course_id == Course.id, ChapterActivity.org_id == Course.org_id,
            CourseChapter.course_id == Course.id, CourseChapter.org_id == Course.org_id,
        ).order_by(Assignment.id).execution_options(populate_existing=True)
    )).all()
    return {(a.course_id, a.assignment_uuid): (a, maximum) for a, maximum in rows}


async def get_policy(db: AsyncSession, course: Course) -> CompletionPolicy:
    rule = await _rule(db, course.id)
    assignments = await _assignments(db, {course.id})
    return CompletionPolicy(
        required_assignment_uuids=rule.required_assignment_uuids if rule else [],
        eligible_assignment_uuids=[uuid for (_, uuid), (_, maximum) in assignments.items() if maximum > 0],
        locked=await _locked(db, course.id, rule),
    )


async def set_policy(db: AsyncSession, course: Course, required: list[str]) -> CompletionPolicy:
    policy = await stage_policy(db, course, required)
    await db.commit()
    return policy


async def stage_policy(db: AsyncSession, course: Course, required: list[str]) -> CompletionPolicy:
    """Validate and persist the policy within the caller's transaction."""
    await _lock_course(db, course.id)
    policy = await get_policy(db, course)
    if policy.locked:
        raise HTTPException(409, "Course completion requirements are locked after enrollment")
    if len(set(required)) != len(required) or not set(required).issubset(policy.eligible_assignment_uuids):
        raise HTTPException(422, "Select distinct published, graded assignments in this course")
    rule = await _rule(db, course.id)
    if rule is None:
        rule = Rule(course_id=course.id)
    rule.required_assignment_uuids = required
    db.add(rule)
    await db.flush()
    policy.required_assignment_uuids = required
    return policy


async def guard_required(
    db: AsyncSession, course_id: int, *, assignment_id: int | None = None,
    activity_ids: Iterable[int] = (), keep_activity_ids: Iterable[int] | None = None,
) -> None:
    """Check before writes, including storage deletion and chapter reordering."""
    await _lock_course(db, course_id)
    rule = await _rule(db, course_id)
    if not rule or not rule.required_assignment_uuids:
        return
    statement = select(Assignment.id).where(
        Assignment.course_id == course_id,
        col(Assignment.assignment_uuid).in_(rule.required_assignment_uuids),
    )
    if keep_activity_ids is not None:
        statement = statement.where(col(Assignment.activity_id).not_in(keep_activity_ids))
    elif assignment_id is not None:
        statement = statement.where(Assignment.id == assignment_id)
    else:
        statement = statement.where(col(Assignment.activity_id).in_(activity_ids))
    if (await db.execute(statement)).first():
        raise HTTPException(409, "This assignment is required for course completion")


def _reason(assignment: Assignment, maximum: int, sub: Submission | None) -> CompletionReason | None:
    from src.services.courses.activities.assignments import saved_assignment_grade

    if sub is None or sub.submission_status != SubmissionStatus.GRADED:
        if maximum <= 0:
            return "unavailable"
        if sub and sub.submission_status in (SubmissionStatus.SUBMITTED, SubmissionStatus.LATE):
            return "pending"
        return "retrying" if sub and (sub.attempt_number or 1) > 1 else "not_submitted"
    try:
        grade = saved_assignment_grade(sub, assignment, maximum)
        if grade["max_grade"] <= 0:
            return "unavailable"
        return None if grade["grade"] > 0 and grade["passed"] is True else "failed"
    except (KeyError, ValueError, TypeError):
        return "unavailable"


async def keep_pass(db: AsyncSession, assignment: Assignment, sub: Submission) -> bool:
    """Call before an attempt is reset. Once passed, the assignment stays passed
    however the later attempts end, until a teacher deletes the submission."""
    if not sub.imagepit_passed and not assignment.ungraded:
        maximum = (await db.execute(
            select(func.coalesce(func.sum(AssignmentTask.max_grade_value), 0))
            .where(AssignmentTask.assignment_id == assignment.id)
        )).scalar_one()
        sub.imagepit_passed = _reason(assignment, maximum, sub) is None
    return sub.imagepit_passed


async def _current_submissions(
    db: AsyncSession, assignment_ids: Iterable[int], user_ids: Iterable[int],
) -> dict[Pair, Submission]:
    """The latest attempt, by assignment and user."""
    current: dict[Pair, Submission] = {}
    for sub in (await db.execute(
        select(Submission)
        .where(col(Submission.assignment_id).in_(assignment_ids), col(Submission.user_id).in_(user_ids))
        .order_by(*submission_order()).execution_options(populate_existing=True)
    )).scalars():
        current.setdefault((sub.assignment_id, sub.user_id), sub)
    return current


async def assignment_states(
    db: AsyncSession, course_ids: Iterable[int], user_id: int,
) -> list[tuple[Assignment, Submission | None, CompletionReason | None]]:
    """Published assignments that give points, each with the learner's latest attempt
    and what keeps it from counting as passed: None when it is."""
    assignments = [item for item in (await _assignments(db, set(course_ids))).values() if item[1] > 0]
    current = await _current_submissions(db, [assignment.id for assignment, _ in assignments], [user_id])
    states = []
    for assignment, maximum in assignments:
        sub = current.get((assignment.id, user_id))
        states.append((assignment, sub, _reason(assignment, maximum, sub)))
    return states


async def completion_results(db: AsyncSession, pairs: Iterable[Pair]) -> dict[Pair, CompletionResult]:
    """A bounded set of queries for an entire trail or gradebook. No private task data."""
    pairs = set(pairs)
    if not pairs:
        return {}
    rules = {cid: required for cid, required in (await db.execute(
        select(Rule.course_id, Rule.required_assignment_uuids)
        .where(col(Rule.course_id).in_({cid for cid, _ in pairs}))
    )).all() if required}
    pairs = {pair for pair in pairs if pair[0] in rules}
    if not pairs:
        return {}

    statuses = {(cid, uid): status for cid, uid, status in (await db.execute(
        select(TrailRun.course_id, TrailRun.user_id, TrailRun.status)
        .where(tuple_(TrailRun.course_id, TrailRun.user_id).in_(pairs))
    )).all()}
    published = {(cid, aid) for cid, aid in (await db.execute(
        select(ChapterActivity.course_id, ChapterActivity.activity_id)
        .join(Activity, Activity.id == ChapterActivity.activity_id)
        .where(col(ChapterActivity.course_id).in_(rules), Activity.published == True)  # noqa: E712
    )).all()}
    totals = {}
    for cid, _ in published:
        totals[cid] = totals.get(cid, 0) + 1
    done = {(cid, uid): count for cid, uid, count in (await db.execute(
        select(TrailStep.course_id, TrailStep.user_id, func.count(func.distinct(TrailStep.activity_id)))
        .join(ChapterActivity, (ChapterActivity.course_id == TrailStep.course_id)
              & (ChapterActivity.activity_id == TrailStep.activity_id))
        .join(Activity, Activity.id == TrailStep.activity_id)
        .where(tuple_(TrailStep.course_id, TrailStep.user_id).in_(pairs),
               TrailStep.complete == True, Activity.published == True)  # noqa: E712
        .group_by(TrailStep.course_id, TrailStep.user_id)
    )).all()}

    assignments = await _assignments(db, set(rules))
    ids = [a.id for (cid, uuid), (a, _) in assignments.items() if uuid in rules[cid]]
    current = await _current_submissions(db, ids, {uid for _, uid in pairs})

    results = {}
    for cid, uid in pairs:
        pair = cid, uid
        reasons: list[CompletionReason] = []
        status = statuses.get(pair)
        if status == StatusEnum.STATUS_PAUSED:
            reasons.append("paused")
        elif status == StatusEnum.STATUS_CANCELLED:
            reasons.append("cancelled")
        elif status is None:
            reasons.append("unavailable")
        if not totals.get(cid) or done.get(pair, 0) < totals[cid]:
            reasons.append("incomplete")
        for uuid in rules[cid]:
            entry = assignments.get((cid, uuid))
            reason = "unavailable"
            if entry:
                assignment, maximum = entry
                sub = current.get((assignment.id, uid))
                reason = None if sub and sub.imagepit_passed else _reason(assignment, maximum, sub)
            if reason and reason not in reasons:
                reasons.append(reason)
        results[pair] = CompletionResult(completed=not reasons, reasons=reasons)
    return results


async def sync_completion(db: AsyncSession, course_id: int, user_id: int) -> bool | None:
    """Serialize evaluations on the enrollment. Only a committed promotion may notify."""
    if not await configured(db, course_id):
        return None
    await db.flush()
    # PostgreSQL: FK checks on concurrent TrailStep inserts already hold KEY SHARE.
    # NO KEY UPDATE serializes writers without conflicting with those FK checks.
    row = (await db.execute(
        select(TrailRun.id, TrailRun.status)
        .where(TrailRun.course_id == course_id, TrailRun.user_id == user_id)
        .with_for_update(key_share=True)
    )).first()
    if not row or row.status not in (StatusEnum.STATUS_IN_PROGRESS, StatusEnum.STATUS_COMPLETED):
        return False
    pair = course_id, user_id
    complete = (await completion_results(db, [pair]))[pair].completed
    target = StatusEnum.STATUS_COMPLETED if complete else StatusEnum.STATUS_IN_PROGRESS
    if row.status != target:
        changed = (await db.execute(
            update(TrailRun).where(TrailRun.id == row.id, TrailRun.status == row.status)
            .values(status=target, update_date=str(datetime.now())).returning(TrailRun.id)
        )).scalar_one_or_none()
        if changed is not None:
            # Tie queued transitions to the actual transaction, so a rollback discards them.
            transaction = db.sync_session.get_transaction()
            events = db.info.setdefault("imagepit_completions", {})
            if complete:
                events[pair] = transaction
            else:
                events.pop(pair, None)
    return complete


async def _notify(db: AsyncSession, course_id: int, user_id: int) -> None:
    course = await db.get(Course, course_id)
    user = await db.get(User, user_id)
    name = analytics_events.COURSE_COMPLETED
    for send, kwargs in (
        (track, dict(event_name=name, user_id=user_id, properties={"course_uuid": course.course_uuid})),
        (record_audit_event, dict(event_type=UserAuditEventType.COURSE_COMPLETED, user_id=user_id,
                                  target_uuid=course.course_uuid, metadata={"course_name": course.name})),
        # The committed transition is the deduplication boundary. A later re-pass
        # must produce a new inbox entry even if the previous entry is unread.
        (emit, dict(
            db=db, type_="imagepit_course_completed", user_ids=[user_id], push=False,
            title="You completed a course", body=course.name, params={"course": course.name},
            path=course_path(course.course_uuid), data={"course_uuid": course.course_uuid},
        )),
        (dispatch_webhooks, dict(event_name=name, data={
            "user": {"user_uuid": user.user_uuid, "email": user.email, "username": user.username},
            "course": {"course_uuid": course.course_uuid, "name": course.name},
        })),
    ):
        try:
            await send(org_id=course.org_id, **kwargs)
        except Exception:
            logger.exception("Course completion delivery failed for course %s", course_id)


async def commit_with_events(db: AsyncSession, request=None) -> None:
    events = db.info.pop("imagepit_completions", {})
    transaction = db.sync_session.get_transaction()
    await db.commit()
    for (cid, uid), origin in events.items():
        if origin is transaction:
            try:
                await _notify(db, cid, uid)
            except Exception:
                logger.exception("Cannot load completion notification data for course %s", cid)


async def commit_completion(db: AsyncSession, course_id: int, user_id: int, request=None) -> bool | None:
    complete = await sync_completion(db, course_id, user_id)
    await commit_with_events(db, request)
    return complete
