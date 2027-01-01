"""Let a learner take back a hand-in with a file before a teacher grades it.

The upstream retry starts over: it needs a final grade and deletes every answer.
A wrong ZIP needs neither. This puts the attempt back to PENDING and keeps the
answers and the files, so the learner replaces one file and hands in again.
"""

from datetime import datetime

from fastapi import HTTPException, Request
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.ee_hooks import notify_ee_learner_progress
from src.db.courses.assignments import (
    Assignment,
    AssignmentTask,
    AssignmentTaskSubmission,
    AssignmentTaskTypeEnum,
    AssignmentUserSubmission,
    AssignmentUserSubmissionRead,
    AssignmentUserSubmissionStatus,
)
from src.db.courses.courses import Course
from src.db.trail_steps import TrailStep
from src.db.users import AnonymousUser, APITokenUser, PublicUser
from src.security.rbac import AccessAction
from src.services.courses import imagepit_completion
from src.services.courses.activities import assignments
from src.services.courses.activities.peer_review import close_superseded_reviews
from src.services.courses.certifications import revoke_user_certificate, sync_trailrun_status

_REOPENABLE = (AssignmentUserSubmissionStatus.SUBMITTED, AssignmentUserSubmissionStatus.LATE)


async def guard_manual_grade(
    db_session: AsyncSession, assignment_id: int, row: AssignmentTaskSubmission, graded_payload
) -> None:
    """Refuse a teacher's score for work the learner has since taken back or replaced.

    The grading page sends the answer back with the score, so a page opened
    before the new hand-in would also put the old file back. Locks the attempt
    like the reopening does; the caller commits.
    """
    attempt = (await db_session.execute(
        select(AssignmentUserSubmission).where(
            AssignmentUserSubmission.user_id == row.user_id,
            AssignmentUserSubmission.assignment_id == assignment_id,
        ).order_by(*imagepit_completion.submission_order())
        .with_for_update().execution_options(populate_existing=True)
    )).scalars().first()
    await db_session.refresh(row)
    current, graded = row.task_submission or {}, graded_payload or {}
    replaced = any(
        key in current and key in graded and current[key] != graded[key] for key in ("fileUUID", "answer")
    )
    if replaced or (attempt and attempt.submission_status == AssignmentUserSubmissionStatus.PENDING):
        raise HTTPException(409, "The learner changed this hand-in. Reload before grading.")


async def reopen_assignment_submission(
    request: Request,
    assignment_uuid: str,
    current_user: PublicUser | AnonymousUser | APITokenUser,
    db_session: AsyncSession,
) -> dict:
    """Put the current user's waiting hand-in back to PENDING, with its answers."""
    assignments._block_api_tokens(current_user)
    if isinstance(current_user, AnonymousUser):
        raise HTTPException(401, "Authentication required")
    user_id = int(current_user.id)

    assignment = (await db_session.execute(
        select(Assignment).where(Assignment.assignment_uuid == assignment_uuid)
    )).scalars().first()
    if not assignment:
        raise HTTPException(404, "Assignment not found")
    course = (await db_session.execute(
        select(Course).where(Course.id == assignment.course_id)
    )).scalars().first()
    if not course:
        raise HTTPException(404, "Course not found")

    # The same gate as the hand-in: course access plus the activity's own lock.
    await assignments.authorize_assignment_access(
        request, db_session, current_user, course.course_uuid, AccessAction.READ,
        activity_id=assignment.activity_id,
    )
    # The learner could not hand in again after the deadline.
    if assignments._is_assignment_past_due(assignment) and not await assignments._is_assignment_instructor(
        request, current_user, course.course_uuid, db_session
    ):
        raise HTTPException(403, "Assignment deadline has passed")

    tasks = (await db_session.execute(
        select(AssignmentTask).where(AssignmentTask.assignment_id == assignment.id)
    )).scalars().all()
    if assignment.ungraded or not any(
        task.assignment_type == AssignmentTaskTypeEnum.FILE_SUBMISSION for task in tasks
    ):
        raise HTTPException(403, "Only graded assignments with a file can be reopened")

    # Locked until the commit, so a second click or a final grade cannot
    # change the attempt between the checks and the write.
    submission = (await db_session.execute(
        select(AssignmentUserSubmission).where(
            AssignmentUserSubmission.user_id == user_id,
            AssignmentUserSubmission.assignment_id == assignment.id,
        ).order_by(*imagepit_completion.submission_order())
        .with_for_update().execution_options(populate_existing=True)
    )).scalars().first()
    if not submission:
        raise HTTPException(404, "Assignment User Submission not found")
    if submission.submission_status not in _REOPENABLE:
        raise HTTPException(409, "Only a hand-in that waits for a grade can be reopened")

    answers = (await db_session.execute(
        select(AssignmentTaskSubmission).where(
            AssignmentTaskSubmission.user_id == user_id,
            col(AssignmentTaskSubmission.assignment_task_id).in_([task.id for task in tasks]),
        ).with_for_update().execution_options(populate_existing=True)
    )).scalars().all()
    # Taking the attempt back now would throw away the teacher's work. The
    # feedback text is no sign of it: the server writes "Server-verified" there.
    if any(row.manually_graded for row in answers):
        raise HTTPException(409, "The teacher has already started grading this hand-in")

    now = str(datetime.now())
    for row in answers:
        # The next hand-in is scored again. The ZIP result stays readable until
        # its file is replaced (java_zip.keep_server_result).
        row.grade = 0
        row.task_submission_grade_feedback = ""
        db_session.add(row)
    await assignments._drop_ai_grade(db_session, assignment.id, user_id)
    passed = await imagepit_completion.keep_pass(db_session, assignment, submission)

    step = (await db_session.execute(
        select(TrailStep).where(
            TrailStep.activity_id == assignment.activity_id, TrailStep.user_id == user_id
        )
    )).scalars().first()
    if step and not passed:
        step.complete = False
        step.teacher_verified = False
        step.grade = ""
        step.update_date = now
        db_session.add(step)

    # A check that is still running compares this number and drops its result.
    submission.attempt_number = int(submission.attempt_number or 1) + 1
    submission.submission_status = AssignmentUserSubmissionStatus.PENDING
    submission.grade = 0
    submission.update_date = now
    db_session.add(submission)

    completion = await imagepit_completion.commit_completion(db_session, course.id, user_id, request)
    await db_session.refresh(submission)
    await close_superseded_reviews(db_session, assignment.id, user_id, submission.attempt_number)

    if completion is not None:
        await assignments._reconcile_certificate_after_grade_change(request, user_id, course, db_session)
    elif not passed:
        await revoke_user_certificate(user_id, course.id, db_session, reason="assignment_reopened")
        await sync_trailrun_status(user_id, course.id, db_session)
    notify_ee_learner_progress(user_id, course.id)

    return {
        "message": "Assignment User Submission reopened",
        "attempt_number": submission.attempt_number,
        "submission": AssignmentUserSubmissionRead.model_validate(submission).model_dump(),
    }
