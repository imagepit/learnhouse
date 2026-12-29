"""Taking back a hand-in with a file before a teacher grades it."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlmodel import select

from src.db.courses.assignments import (
    AssignmentTaskCreate,
    AssignmentTaskSubmission,
    AssignmentTaskSubmissionUpdate,
    AssignmentTaskTypeEnum,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
)
from src.db.trail_steps import TrailStep
from src.services.courses.activities import assignments
from src.services.courses.activities.imagepit_resubmission import reopen_assignment_submission
from src.tests.services.test_java_zip import handed_in as _handed_in
from src.tests.services.test_java_zip import judge as _judge
from src.tests.services.test_java_zip import make_zip, run_result

handed_in, judge = _handed_in, _judge
Status = AssignmentUserSubmissionStatus


@pytest.fixture
async def waiting(judge, handed_in, db, assignment, admin_user, regular_user, mock_request):
    """A ZIP and a written answer, handed in and waiting for a teacher."""
    judge.run.return_value = run_result((0, "private-1000"), (0, "wrong"))
    assignment.auto_grading = False
    db.add(assignment)
    await db.commit()
    written = await assignments.create_assignment_task(
        mock_request, assignment.assignment_uuid,
        AssignmentTaskCreate(
            title="理由", description="", hint="", assignment_type=AssignmentTaskTypeEnum.SHORT_ANSWER,
            contents={"prompt": "x"}, max_grade_value=20,
        ), admin_user, db,
    )
    await handed_in.save({"fileUUID": handed_in.name})
    await assignments.handle_assignment_task_submission(
        mock_request, written.assignment_task_uuid,
        AssignmentTaskSubmissionUpdate(task_submission={"answer": "書いた理由"}), regular_user, db,
    )
    assert (await handed_in.submit()).submission_status == Status.SUBMITTED
    handed_in.written = written
    return handed_in


async def _reopen(db, assignment, user, request):
    return await reopen_assignment_submission(request, assignment.assignment_uuid, user, db)


async def _refused(status, *args):
    with pytest.raises(HTTPException) as error:
        await _reopen(*args)
    assert error.value.status_code == status


async def test_wrong_zip_is_replaced_and_the_written_answer_stays(
    waiting, judge, db, assignment, regular_user, mock_request
):
    first = await waiting.row()
    assert first.grade not in (0, 100)
    result = await _reopen(db, assignment, regular_user, mock_request)
    assert (result["attempt_number"], result["submission"]["submission_status"]) == (2, Status.PENDING)

    row = await waiting.row()
    assert (row.task_submission["fileUUID"], row.grade) == (waiting.name, 0)
    assert row.task_submission["auto_check"]["status"] == "graded"  # Readable while fixing the program.
    answers = (await db.execute(select(AssignmentTaskSubmission))).scalars().all()
    assert [a.task_submission["answer"] for a in answers if "answer" in a.task_submission] == ["書いた理由"]
    step = (await db.execute(
        select(TrailStep).where(TrailStep.activity_id == assignment.activity_id)
    )).scalars().one()
    assert step.complete is False

    # The old result goes with the old file, and the new file is scored.
    await waiting.save({"fileUUID": "new_" + waiting.name})
    assert "auto_check" not in (await waiting.row()).task_submission
    judge.read.return_value = make_zip({"Main.java": "class Main { }"})
    judge.run.return_value = run_result((0, "private-1000"), (0, "750円\n余り0円"))
    attempt = await waiting.submit()
    row = await waiting.row()
    assert (attempt.submission_status, attempt.attempt_number, row.grade) == (Status.SUBMITTED, 2, 100)
    assert judge.read.call_args.args[0].endswith("/subs/new_" + waiting.name)
    assert len((await db.execute(select(AssignmentUserSubmission))).scalars().all()) == 1
    await db.refresh(step)
    assert step.complete is True


async def test_a_second_click_is_refused(waiting, db, assignment, regular_user, mock_request):
    await _reopen(db, assignment, regular_user, mock_request)
    await _refused(409, db, assignment, regular_user, mock_request)


@pytest.mark.parametrize("change", [{"manually_graded": True}, {"task_submission_grade_feedback": "よい"}])
async def test_grading_that_has_started_wins(waiting, change, db, assignment, regular_user, mock_request):
    row = await waiting.row()
    for field, value in change.items():
        setattr(row, field, value)
    db.add(row)
    await db.commit()
    await _refused(409, db, assignment, regular_user, mock_request)
    row = await waiting.row()
    assert all(getattr(row, field) == value for field, value in change.items())


async def test_a_final_grade_stays(waiting, db, assignment, regular_user, admin_user, mock_request):
    await assignments.grade_assignment_submission(
        mock_request, regular_user.id, assignment.assignment_uuid, admin_user, db
    )
    await _refused(409, db, assignment, regular_user, mock_request)


async def test_deadline_and_ungraded_work_are_refused(waiting, db, assignment, regular_user, mock_request):
    assignment.due_date = str((datetime.now() - timedelta(days=2)).date())
    db.add(assignment)
    await db.commit()
    await _refused(403, db, assignment, regular_user, mock_request)
    assignment.due_date, assignment.ungraded = None, True
    db.add(assignment)
    await db.commit()
    await _refused(403, db, assignment, regular_user, mock_request)


async def test_an_assignment_without_a_file_is_refused(
    waiting, db, assignment, assignment_task, regular_user, mock_request
):
    assignment_task.assignment_type = AssignmentTaskTypeEnum.SHORT_ANSWER
    db.add(assignment_task)
    await db.commit()
    await _refused(403, db, assignment, regular_user, mock_request)


async def test_only_the_learners_own_hand_in(waiting, db, assignment, regular_user, admin_user, mock_request):
    await _refused(404, db, assignment, admin_user, mock_request)
    attempt = (await db.execute(select(AssignmentUserSubmission))).scalars().one()
    assert (attempt.user_id, attempt.submission_status) == (regular_user.id, Status.SUBMITTED)
