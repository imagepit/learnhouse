"""Taking back a hand-in with a file before a teacher grades it."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.assignments import (
    AssignmentTaskCreate,
    AssignmentTaskSubmission,
    AssignmentTaskSubmissionUpdate,
    AssignmentTaskTypeEnum,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
)
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CourseCompletionRule
from src.db.trail_steps import TrailStep
from src.db.users import AnonymousUser
from src.routers.courses.assignments import router
from src.security.auth import get_current_user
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


async def test_taking_back_a_later_attempt_keeps_the_pass(
    waiting, db, assignment, regular_user, admin_user, mock_request
):
    uuid = assignment.assignment_uuid
    row = await waiting.row()
    row.grade, row.manually_graded = 100, True
    assignment.allow_retries = True
    db.add_all([row, assignment])
    await db.commit()
    graded = await assignments.grade_assignment_submission(mock_request, regular_user.id, uuid, admin_user, db)
    assert graded["passed"]
    await assignments.retry_assignment_submission(mock_request, uuid, regular_user, db)
    await waiting.save({"fileUUID": "new_" + waiting.name})
    assert (await waiting.submit()).submission_status == Status.SUBMITTED

    assert (await _reopen(db, assignment, regular_user, mock_request))["attempt_number"] == 3
    step = (await db.execute(
        select(TrailStep).where(TrailStep.activity_id == assignment.activity_id)
    )).scalars().one()
    assert step.complete is True


async def test_a_second_click_is_refused(waiting, db, assignment, regular_user, mock_request):
    await _reopen(db, assignment, regular_user, mock_request)
    await _refused(409, db, assignment, regular_user, mock_request)


async def test_grading_that_has_started_wins(waiting, db, assignment, regular_user, mock_request):
    row = await waiting.row()
    row.manually_graded, row.grade = True, 0  # A teacher's zero counts too.
    db.add(row)
    await db.commit()
    await _refused(409, db, assignment, regular_user, mock_request)
    assert (await waiting.row()).manually_graded is True


async def test_an_old_grading_page_cannot_score_or_restore_the_old_file(
    waiting, db, assignment, assignment_task, regular_user, admin_user, mock_request
):
    before = await waiting.row()
    uuid, old_payload = before.assignment_task_submission_uuid, dict(before.task_submission)

    async def score(payload):
        await assignments.handle_assignment_task_submission(
            mock_request, assignment_task.assignment_task_uuid,
            AssignmentTaskSubmissionUpdate(
                assignment_task_submission_uuid=uuid, task_submission=payload, grade=70, manually_graded=True,
            ), admin_user, db,
        )

    await _reopen(db, assignment, regular_user, mock_request)
    with pytest.raises(HTTPException) as taken_back:
        await score(old_payload)
    await waiting.save({"fileUUID": "new_" + waiting.name})
    await waiting.submit()
    with pytest.raises(HTTPException) as replaced:
        await score(old_payload)
    assert (taken_back.value.status_code, replaced.value.status_code) == (409, 409)
    row = await waiting.row()
    assert (row.task_submission["fileUUID"], row.manually_graded) == ("new_" + waiting.name, False)

    await score(dict(row.task_submission))
    row = await waiting.row()
    assert (row.grade, row.manually_graded) == (70, True)


async def test_a_note_from_the_automatic_check_is_not_a_teacher(
    waiting, db, assignment, regular_user, mock_request
):
    row = await waiting.row()
    row.task_submission_grade_feedback = "Server-verified: correct"
    db.add(row)
    await db.commit()
    await _reopen(db, assignment, regular_user, mock_request)
    assert (await waiting.row()).task_submission_grade_feedback == ""


async def test_an_unchecked_new_zip_never_shows_the_old_score(
    waiting, judge, db, assignment, regular_user, mock_request
):
    await _reopen(db, assignment, regular_user, mock_request)
    await waiting.save({"fileUUID": "new_" + waiting.name})
    judge.run.return_value = None
    await waiting.submit()
    row = await waiting.row()
    assert (row.grade, row.task_submission["auto_check"]["status"]) == (0, "pending")


async def test_a_final_grade_stops_when_the_learner_was_faster(
    waiting, db, engine, assignment, regular_user, admin_user, mock_request, monkeypatch
):
    original = assignments._apply_grade_and_finalize

    async def reopen_first(**kwargs):
        async with AsyncSession(engine, expire_on_commit=False) as other:
            await _reopen(other, assignment, regular_user, mock_request)
        return await original(**kwargs)

    monkeypatch.setattr(assignments, "_apply_grade_and_finalize", reopen_first)
    with pytest.raises(HTTPException) as conflict:
        await assignments.grade_assignment_submission(
            mock_request, regular_user.id, assignment.assignment_uuid, admin_user, db
        )
    assert conflict.value.status_code == 409
    attempt = (await db.execute(
        select(AssignmentUserSubmission).execution_options(populate_existing=True)
    )).scalars().one()
    assert (attempt.submission_status, attempt.attempt_number) == (Status.PENDING, 2)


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


async def test_route_reopens_and_updates_required_work(
    waiting, db, assignment, course, regular_user
):
    # Handing in locked the course rule, so set the required work directly.
    rule = (await db.execute(
        select(CourseCompletionRule).where(CourseCompletionRule.course_id == course.id)
    )).scalars().one()
    rule.required_assignment_uuids = [assignment.assignment_uuid]
    db.add(rule)
    await db.commit()
    app = FastAPI()
    app.include_router(router, prefix="/assignments")
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: regular_user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/assignments/{assignment.assignment_uuid}/submissions/me/reopen")
    assert (response.status_code, response.json()["attempt_number"]) == (200, 2)


async def test_missing_records_and_signed_out_users_are_refused(
    waiting, db, assignment, course, regular_user, mock_request
):
    await _refused(401, db, assignment, AnonymousUser(), mock_request)
    with pytest.raises(HTTPException) as missing:
        await reopen_assignment_submission(mock_request, "assignment_missing", regular_user, db)
    assert missing.value.status_code == 404
    await db.execute(delete(Course).where(Course.id == course.id))
    await _refused(404, db, assignment, regular_user, mock_request)
