"""
Tests for ``_student_may_see_answer_key``, the gate that decides whether a
student receives the correct-answer key in the task GET payload.

Covers the base contract (opt-in + own submission GRADED + PublicUser). Every
graded attempt reveals the key, also while the student can still RETRY; starting
the next attempt closes it again.
"""

from datetime import datetime

import pytest

from src.db.courses.assignments import (
    Assignment,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
    GradingTypeEnum,
)
from src.db.users import AnonymousUser
from src.services.courses.activities.assignments import _student_may_see_answer_key


async def _make(
    db,
    org,
    course,
    chapter,
    activity,
    user,
    *,
    show_correct_answers=True,
    allow_retries=False,
    max_retries=0,
    status=AssignmentUserSubmissionStatus.GRADED,
    attempt_number=1,
    with_submission=True,
):
    assignment = Assignment(
        title="Reveal",
        description="x",
        due_date="2030-01-01",
        published=True,
        grading_type=GradingTypeEnum.NUMERIC,
        show_correct_answers=show_correct_answers,
        allow_retries=allow_retries,
        max_retries=max_retries,
        org_id=org.id,
        course_id=course.id,
        chapter_id=chapter.id,
        activity_id=activity.id,
        assignment_uuid=f"assignment_reveal_{show_correct_answers}_{allow_retries}_{max_retries}_{attempt_number}_{status}_{with_submission}",
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )
    db.add(assignment)
    await db.commit()
    await db.refresh(assignment)

    if with_submission:
        db.add(
            AssignmentUserSubmission(
                user_id=user.id,
                assignment_id=assignment.id,
                grade=0,
                submission_status=status,
                attempt_number=attempt_number,
                assignmentusersubmission_uuid=f"aus_reveal_{assignment.id}",
                creation_date=str(datetime.now()),
                update_date=str(datetime.now()),
            )
        )
        await db.commit()
    return assignment


class TestStudentMaySeeAnswerKey:
    @pytest.mark.asyncio
    async def test_opt_out_never_reveals(self, db, org, course, chapter, activity, regular_user):
        a = await _make(db, org, course, chapter, activity, regular_user, show_correct_answers=False)
        assert await _student_may_see_answer_key(regular_user, a, db) is False

    @pytest.mark.asyncio
    async def test_anonymous_never_reveals(self, db, org, course, chapter, activity, regular_user):
        a = await _make(db, org, course, chapter, activity, regular_user)
        assert await _student_may_see_answer_key(AnonymousUser(), a, db) is False

    @pytest.mark.asyncio
    async def test_not_graded_does_not_reveal(self, db, org, course, chapter, activity, regular_user):
        a = await _make(
            db, org, course, chapter, activity, regular_user,
            status=AssignmentUserSubmissionStatus.SUBMITTED,
        )
        assert await _student_may_see_answer_key(regular_user, a, db) is False

    @pytest.mark.asyncio
    async def test_no_submission_does_not_reveal(self, db, org, course, chapter, activity, regular_user):
        a = await _make(db, org, course, chapter, activity, regular_user, with_submission=False)
        assert await _student_may_see_answer_key(regular_user, a, db) is False

    @pytest.mark.asyncio
    async def test_graded_no_retries_reveals(self, db, org, course, chapter, activity, regular_user):
        a = await _make(db, org, course, chapter, activity, regular_user, allow_retries=False)
        assert await _student_may_see_answer_key(regular_user, a, db) is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("max_retries", [0, 3], ids=["unlimited", "1 of 3"])
    async def test_each_graded_attempt_reveals_while_retries_remain(
        self, db, org, course, chapter, activity, regular_user, max_retries
    ):
        a = await _make(
            db, org, course, chapter, activity, regular_user,
            allow_retries=True, max_retries=max_retries,
        )
        assert await _student_may_see_answer_key(regular_user, a, db) is True

    @pytest.mark.asyncio
    async def test_a_started_retry_closes_the_key(self, db, org, course, chapter, activity, regular_user):
        a = await _make(
            db, org, course, chapter, activity, regular_user, allow_retries=True,
            attempt_number=2, status=AssignmentUserSubmissionStatus.PENDING,
        )
        assert await _student_may_see_answer_key(regular_user, a, db) is False

    @pytest.mark.asyncio
    async def test_bounded_retries_exhausted_reveals(self, db, org, course, chapter, activity, regular_user):
        # attempt 3 of 3 → no retry remaining → safe to reveal.
        a = await _make(
            db, org, course, chapter, activity, regular_user,
            allow_retries=True, max_retries=3, attempt_number=3,
        )
        assert await _student_may_see_answer_key(regular_user, a, db) is True


async def test_quiz_explanation_follows_current_grade_and_answer_release(
    db, assignment, assignment_task, regular_user, mock_request,
):
    """IMAGEPIT: the list and individual task use the same attempt, even on retry."""
    from src.db.courses.assignments import AssignmentTaskTypeEnum
    from src.services.courses.activities.assignments import read_assignment_task, read_assignment_tasks

    assignment.show_correct_answers = True
    assignment.allow_retries = True
    assignment_task.assignment_type = AssignmentTaskTypeEnum.QUIZ
    assignment_task.contents = {"questions": [{
        "questionText": "**Capital**", "questionTextFormat": "markdown", "explanation": "Paris is the capital.",
        "options": [{"text": "Paris", "assigned_right_answer": True}],
    }]}

    async def check(visible):
        await db.commit()
        tasks = await read_assignment_tasks(mock_request, assignment.assignment_uuid, regular_user, db)
        single = await read_assignment_task(mock_request, assignment_task.assignment_task_uuid, regular_user, db)
        assert len(tasks) == 1 and single.contents == tasks[0].contents
        question = single.contents["questions"][0]
        assert question["questionTextFormat"] == "markdown"
        if visible:
            assert question["explanation"] == "Paris is the capital."
            assert question["options"][0]["assigned_right_answer"] is True
        else:
            assert "explanation" not in question
            assert "assigned_right_answer" not in question["options"][0]

    await check(False)
    sub = AssignmentUserSubmission(
        user_id=regular_user.id, assignment_id=assignment.id, grade=0,
        assignmentusersubmission_uuid="aus_quiz",
        creation_date=str(datetime.now()), update_date=str(datetime.now()),
    )
    db.add(sub)
    for attempt in (1, 2):
        sub.attempt_number = attempt
        sub.submission_status = AssignmentUserSubmissionStatus.PENDING
        await check(False)
        sub.submission_status = AssignmentUserSubmissionStatus.SUBMITTED
        await check(False)
        sub.submission_status = AssignmentUserSubmissionStatus.GRADED
        await check(True)
    assignment.show_correct_answers = False
    await check(False)
