"""Regression tests for IMAGEPIT course requirements, using persisted submissions."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Response
from sqlmodel import select

from src.db.courses.activities import ActivityTypeEnum, ActivityUpdate
from src.db.courses.assignments import (
    AssignmentTaskUpdate, AssignmentUpdate, AssignmentUserSubmission as Submission,
    AssignmentUserSubmissionStatus as Status,
)
from src.db.courses.chapters import Chapter, ChapterUpdateOrder
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.imagepit_completion import CompletionSelection, CourseCompletionRule
from src.db.notifications import Notification, NotificationPreference
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.db.users import APITokenUser, PublicUser
from src.routers.courses.imagepit_gradebook import read_completion_policy, update_completion_policy
from src.services.courses import chapters, imagepit_completion as completion
from src.services.courses.activities import activities, assignments
from src.tests.services.test_code_blanks import attempt, definition  # noqa: F401


@pytest.fixture
async def eligible(db, activity, assignment, assignment_task):
    activity.activity_type = ActivityTypeEnum.TYPE_ASSIGNMENT
    await db.commit()
    return assignment.assignment_uuid


@pytest.fixture
async def enrolled(db, course, eligible, regular_user, activity):
    await completion.set_policy(db, course, [eligible])
    await completion.lock_enrollment(db, course.id)
    trail = Trail(org_id=course.org_id, user_id=regular_user.id)
    db.add(trail)
    await db.flush()
    run = TrailRun(trail_id=trail.id, course_id=course.id, user_id=regular_user.id,
                   org_id=course.org_id, creation_date="", update_date="")
    db.add(run)
    await db.flush()
    db.add(TrailStep(trailrun_id=run.id, trail_id=trail.id, user_id=regular_user.id,
                     activity_id=activity.id, course_id=course.id, org_id=course.org_id,
                     creation_date="", update_date="", complete=True, teacher_verified=False, grade=""))
    await db.commit()
    return course.id, regular_user.id


async def decision(db, pair):
    return (await completion.completion_results(db, [pair]))[pair]


async def test_settings_require_both_permissions_and_precede_enrollment(
    db, course, eligible, regular_user, admin_user, mock_request,
):
    args = mock_request, Response(), course.course_uuid
    admin = PublicUser.model_validate(admin_user)
    learner = PublicUser.model_validate(regular_user)
    db.add(Chapter(id=2, name="Introduction", chapter_uuid="chapter_intro", org_id=course.org_id, course_id=course.id))
    db.add(CourseChapter(course_id=course.id, org_id=course.org_id, chapter_id=2,
                         order=0, creation_date="", update_date=""))
    await db.commit()
    read = await read_completion_policy(*args, admin, db)
    assert read.eligible_assignment_uuids == [eligible]
    assert [item.model_dump() for item in read.assignments] == [
        dict(assignment_uuid=eligible, title="Test Assignment", chapter_id=1),
    ]
    assert [item.model_dump() for item in read.chapters] == [
        dict(id=2, name="Introduction"), dict(id=1, name="Test Chapter"),
    ]
    with pytest.raises(HTTPException) as forbidden:
        await read_completion_policy(*args, APITokenUser(id=1, org_id=1), db)
    assert forbidden.value.status_code == 403
    assert not read.locked and not read.required_assignment_uuids
    assert args[1].headers["Cache-Control"] == "private, no-store"

    async def save(uuids, actor=admin):
        return await update_completion_policy(
            *args, CompletionSelection(required_assignment_uuids=uuids), actor, db,
        )
    with pytest.raises(HTTPException) as denied:
        await save([eligible], learner)
    assert denied.value.status_code == 403
    for uuids in ([eligible, eligible], ["assignment_foreign"]):
        with pytest.raises(HTTPException) as invalid:
            await save(uuids)
        assert invalid.value.status_code == 422
    saved = await save([eligible])
    assert saved.required_assignment_uuids == [eligible]
    assert saved.assignments == read.assignments and saved.chapters == read.chapters
    assert not (await save([])).required_assignment_uuids
    await completion.lock_enrollment(db, course.id)
    await db.commit()
    await completion.lock_enrollment(db, course.id)
    assert (await read_completion_policy(*args, admin, db)).locked
    with pytest.raises(HTTPException) as locked:
        await save([eligible])
    assert locked.value.status_code == 409
    assert await completion.commit_completion(db, course.id, regular_user.id) is None
    assert await completion.completion_results(db, []) == {}


async def test_existing_submissions_and_removed_enrollment_freeze_settings(
    db, course, eligible, user_submission,
):
    assert (await completion.get_policy(db, course)).locked
    await completion.lock_enrollment(db, course.id)
    await db.delete(user_submission)
    await db.commit()
    assert (await completion.get_policy(db, course)).locked


@pytest.mark.parametrize("actor", ["learner", "admin", "bulk"])
async def test_last_pre_migration_withdrawal_keeps_requirements_frozen(
    db, course, eligible, regular_user, mock_request, actor,
):
    from src.services.admin import admin
    from src.services.trail import trail

    uid = regular_user.id
    history = Trail(org_id=course.org_id, user_id=uid)
    db.add(history)
    await db.flush()
    db.add(TrailRun(trail_id=history.id, course_id=course.id, user_id=uid,
                    org_id=course.org_id, creation_date="", update_date=""))
    await db.commit()
    assert await db.get(CourseCompletionRule, course.id) is None
    assert (await completion.get_policy(db, course)).locked
    token = APITokenUser(org_id=course.org_id, rights={"courses": {"action_update": True}})
    if actor == "learner":
        await trail.remove_course_from_trail(mock_request, PublicUser.model_validate(regular_user), course.course_uuid, db)
    elif actor == "admin":
        await admin.unenroll_user(token, uid, course.course_uuid, db)
    else:
        await admin.bulk_unenroll_users(token, course.course_uuid, [uid], db)
    assert (await db.exec(select(TrailRun))).all() == []
    with pytest.raises(HTTPException) as locked:
        await completion.set_policy(db, course, [eligible])
    assert locked.value.status_code == 409
    assert (await completion.get_policy(db, course)).locked


async def test_current_attempt_and_saved_grade_control_completion(
    db, enrolled, assignment, assignment_task, activity,
):
    assert (await decision(db, enrolled)).reasons == ["not_submitted"]
    sub = Submission(assignment_id=assignment.id, user_id=enrolled[1], grade=0,
                     submission_status=Status.SUBMITTED, assignmentusersubmission_uuid="submission",
                     creation_date="", update_date="")
    db.add(sub)
    assignment.pass_threshold_percentage = 0
    await db.flush()
    for state, expected in [(Status.SUBMITTED, "pending"), (Status.LATE, "pending"),
                            (Status.GRADED, "failed"), (Status.PENDING, "retrying")]:
        sub.submission_status = state
        sub.attempt_number = 2
        await db.flush()
        assert (await decision(db, enrolled)).reasons == [expected]
    sub.submission_status = Status.GRADED
    assignment.pass_threshold_percentage = 70
    sub.grade = 69
    await db.flush()
    assert (await decision(db, enrolled)).reasons == ["failed"]
    sub.grade = 70
    await db.flush()
    assert (await decision(db, enrolled)).completed
    assignment_task.max_grade_value = 0
    await db.flush()
    assert (await decision(db, enrolled)).reasons == ["unavailable"]
    sub.grade_snapshot = {"grade": {"max_grade": 100, "grade": 70, "passed": True}}
    await db.flush()
    assert (await decision(db, enrolled)).completed
    sub.grade_snapshot = {"grade": {}}
    await db.flush()
    assert not (await decision(db, enrolled)).completed
    sub.submission_status = Status.PENDING
    await db.flush()
    assert (await decision(db, enrolled)).reasons == ["unavailable"]
    assignment_task.max_grade_value = 100
    sub.grade_snapshot = None
    assignment.ungraded = True
    await db.flush()
    assert (await decision(db, enrolled)).reasons == ["unavailable"]
    assignment.ungraded = False
    activity.published = False
    await db.flush()
    assert (await decision(db, enrolled)).reasons == ["incomplete", "unavailable"]
    activity.published = True
    sub.submission_status = Status.GRADED
    await db.flush()
    assert (await decision(db, enrolled)).completed


@pytest.mark.parametrize("enabled", [True, False])
async def test_completion_notifies_only_the_learner_on_each_promotion(
    db, course, enrolled, graded_submission, enabled, monkeypatch,
):
    from unittest.mock import Mock

    for name in ("track", "record_audit_event", "dispatch_webhooks"):
        monkeypatch.setattr(completion, name, AsyncMock())
    push = Mock()
    monkeypatch.setattr("src.services.notifications.push.schedule_push", push)
    user_id = enrolled[1]
    db.add(NotificationPreference(user_id=user_id, channels={"courses": {"in_app": enabled}}))
    graded_submission.grade = 0
    await db.commit()

    async def inbox():
        return (await db.exec(select(Notification).where(Notification.type == "imagepit_course_completed"))).all()

    assert not await completion.commit_completion(db, *enrolled)
    assert not await inbox()
    for count in [1, 2]:
        graded_submission.grade = 90
        assert await completion.sync_completion(db, *enrolled)
        assert len(await inbox()) == (count - 1 if enabled else 0)
        await completion.commit_with_events(db)
        assert await completion.commit_completion(db, *enrolled)
        rows = await inbox()
        assert len(rows) == (count if enabled else 0)
        for row in rows:
            assert (row.user_id, row.org_id, row.audience, row.category) == (user_id, course.org_id, "personal", "courses")
            assert row.data == {
                "course_uuid": course.course_uuid,
                "params": {"course": course.name},
                "path": "/course/" + course.course_uuid.removeprefix("course_"),
            }
        graded_submission.grade = 0
        assert not await completion.commit_completion(db, *enrolled)
    assert len(await inbox()) == (2 if enabled else 0)
    push.assert_not_called()


async def test_status_and_events_follow_committed_transitions_only(
    db, enrolled, graded_submission, monkeypatch, caplog,
):
    track, audit, hook = AsyncMock(), AsyncMock(), AsyncMock()
    for name, mock in zip(("track", "record_audit_event", "dispatch_webhooks"), (track, audit, hook)):
        monkeypatch.setattr(completion, name, mock)
    sub = graded_submission
    sub.grade = 90
    await db.commit()
    assert await completion.sync_completion(db, *enrolled)
    track.assert_not_awaited()
    await db.rollback()
    await completion.commit_with_events(db)
    track.assert_not_awaited()
    track.side_effect = RuntimeError("analytics offline")
    assert await completion.commit_completion(db, *enrolled)
    assert await completion.commit_completion(db, *enrolled)
    assert "delivery failed" in caplog.text
    assert track.await_count == audit.await_count == hook.await_count == 1
    run = (await db.exec(select(TrailRun))).one()
    assert run.status == StatusEnum.STATUS_COMPLETED
    sub.grade = 0
    await completion.commit_completion(db, *enrolled)
    assert run.status == StatusEnum.STATUS_IN_PROGRESS
    assert hook.await_count == 1
    sub.grade = 90
    await completion.commit_completion(db, *enrolled)
    assert hook.await_count == 2
    for state, label in [(StatusEnum.STATUS_CANCELLED, "cancelled"), (StatusEnum.STATUS_PAUSED, "paused")]:
        run.status = state
        assert not await completion.commit_completion(db, *enrolled)
        assert run.status == state
        assert (await decision(db, enrolled)).reasons == [label]
    await db.delete(run)
    await db.commit()
    assert not await completion.sync_completion(db, *enrolled)
    assert "unavailable" in (await decision(db, enrolled)).reasons
    assert track.await_count == audit.await_count == hook.await_count == 2


async def test_required_assignment_cannot_be_removed_or_bypassed(
    db, mock_request, admin_user, enrolled, assignment, assignment_task, course, chapter, activity,
):
    admin = PublicUser.model_validate(admin_user)
    uuid = assignment.assignment_uuid
    task = assignment_task.assignment_task_uuid
    order = ChapterUpdateOrder(chapter_order_by_ids=[])
    for action, args in [
        (assignments.delete_assignment, (uuid,)),
        (assignments.update_assignment, (uuid, AssignmentUpdate(ungraded=True))),
        (assignments.update_assignment, (uuid, AssignmentUpdate(published=False))),
        (assignments.update_assignment_task, (task, AssignmentTaskUpdate(max_grade_value=0))),
        (assignments.delete_assignment_task, (task,)),
        (activities.update_activity, (ActivityUpdate(published=False), activity.activity_uuid)),
        (activities.delete_activity, (activity.activity_uuid,)),
        (chapters.delete_chapter, (chapter.id,)),
        (chapters.reorder_chapters_and_activities, (course.course_uuid, order)),
    ]:
        with pytest.raises(HTTPException) as error:
            await action(mock_request, *args, admin, db)
        assert error.value.status_code == 409, (action.__name__, error.value.detail)
    assert assignment.published and not assignment.ungraded and activity.published
    assert assignment_task.max_grade_value == 100
    await completion.guard_required(db, course.id, keep_activity_ids=[activity.id])
    await db.delete(assignment)
    await db.flush()
    assert (await db.get(CourseCompletionRule, course.id)).required_assignment_uuids == [uuid]
    assert (await decision(db, enrolled)).reasons == ["unavailable"]


async def test_invitation_freezes_the_unconfigured_policy(db, course, regular_user):
    from src.services.orgs.invitations.apply import _grant_courses

    assert await _grant_courses(db, course.org_id, regular_user.id, [course.course_uuid])
    await db.commit()
    assert (await completion.get_policy(db, course)).locked
    await completion.guard_required(db, course.id, activity_ids=[1])
    assert await completion.completion_results(db, [(course.id, regular_user.id)]) == {}


async def test_notification_load_error_leaves_grade_committed(db, enrolled, graded_submission, monkeypatch, caplog):
    monkeypatch.setattr(completion, "_notify", AsyncMock(side_effect=RuntimeError("Unavailable")))
    graded_submission.grade = 100
    assert await completion.commit_completion(db, *enrolled)
    assert "Cannot load completion notification" in caplog.text
    assert (await db.exec(select(TrailRun.status))).one() == StatusEnum.STATUS_COMPLETED


async def assert_assignment_completion(db, pair, reasons):
    result = await decision(db, pair)
    assert result.completed is (not reasons)
    assert result.reasons == reasons
    status = (await db.exec(select(TrailRun.status).where(
        TrailRun.course_id == pair[0], TrailRun.user_id == pair[1],
    ))).one()
    assert status == (StatusEnum.STATUS_IN_PROGRESS if reasons else StatusEnum.STATUS_COMPLETED)


async def save_learner_answer(db, request, task, learner, payload):
    from src.db.courses.assignments import AssignmentTaskSubmissionUpdate

    return await assignments.handle_assignment_task_submission(
        request, task.assignment_task_uuid,
        AssignmentTaskSubmissionUpdate(task_submission=payload), learner, db,
    )


async def set_teacher_score(db, request, task, answer, teacher, score):
    from src.db.courses.assignments import AssignmentTaskSubmissionUpdate

    return await assignments.handle_assignment_task_submission(
        request, task.assignment_task_uuid,
        AssignmentTaskSubmissionUpdate(
            assignment_task_submission_uuid=answer.assignment_task_submission_uuid,
            grade=score,
            manually_graded=True,
        ),
        teacher, db,
    )


@pytest.fixture
def assignment_event_db(engine, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from sqlmodel.ext.asyncio.session import AsyncSession

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("src.core.events.database._async_session_factory", factory)
    monkeypatch.setattr("src.services.webhooks.dispatch._deliver_webhooks", AsyncMock())
    return factory


@pytest.mark.usefixtures("assignment_event_db")
@pytest.mark.parametrize("auto_grading", [False, True], ids=["pending", "auto-graded"])
async def test_first_assignment_submission_locks_policy_and_records_progress(
    db, mock_request, course, eligible, assignment, assignment_task, regular_user, monkeypatch,
    auto_grading, analytics_queue,
):
    from src.db.user_audit_events import UserAuditEvent, UserAuditEventType
    from src.services.analytics import events

    webhook = AsyncMock()
    monkeypatch.setattr(completion, "dispatch_webhooks", webhook)
    monkeypatch.setattr(assignments, "dispatch_webhooks", webhook)
    await completion.set_policy(db, course, [eligible])
    assignment.auto_grading = auto_grading
    await db.commit()
    assert not (await completion.get_policy(db, course)).locked

    await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "4"})
    assert not (await completion.get_policy(db, course)).locked
    submitted = await assignments.create_assignment_submission(mock_request, eligible, regular_user, db)

    assert (await completion.get_policy(db, course)).locked
    assert (await db.exec(select(TrailStep.complete))).one() is True
    assert submitted.submission_status == (Status.GRADED if auto_grading else Status.SUBMITTED)
    await assert_assignment_completion(db, (course.id, regular_user.id), [] if auto_grading else ["pending"])
    assert [call.kwargs["event_name"] for call in webhook.await_args_list].count(
        events.COURSE_COMPLETED
    ) == int(auto_grading)
    assert [event["event_name"] for event in analytics_queue].count(events.COURSE_COMPLETED) == int(auto_grading)
    audit_types = (await db.exec(select(UserAuditEvent.event_type))).all()
    assert audit_types.count(UserAuditEventType.COURSE_COMPLETED) == int(auto_grading)


@pytest.mark.usefixtures("assignment_event_db")
async def test_manual_grading_retry_and_rejection_update_completion(
    db, mock_request, enrolled, assignment, assignment_task, admin_user, regular_user, monkeypatch,
):
    completion_webhook = AsyncMock()
    monkeypatch.setattr(completion, "dispatch_webhooks", completion_webhook)
    assignment.allow_retries = True
    assignment.pass_threshold_percentage = 70
    await db.commit()
    uuid = assignment.assignment_uuid

    async def hand_in(expected):
        answer = await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "4"})
        submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
        await assert_assignment_completion(db, enrolled, expected)
        return answer, submitted

    async def grade(answer, score):
        await set_teacher_score(db, mock_request, assignment_task, answer, admin_user, score)
        return await assignments.grade_assignment_submission(mock_request, regular_user.id, uuid, admin_user, db)

    answer, submitted = await hand_in(["pending"])
    assert (await grade(answer, 80))["passed"]
    await assert_assignment_completion(db, enrolled, [])
    assert completion_webhook.await_count == 1

    await assignments.update_assignment_task(
        mock_request, assignment_task.assignment_task_uuid,
        AssignmentTaskUpdate(max_grade_value=120), admin_user, db,
    )
    saved_grade = await assignments.get_grade_assignment_submission(
        mock_request, regular_user.id, uuid, regular_user, db,
    )
    assert saved_grade["grade"] == 80 and saved_grade["max_grade"] == 100
    await assert_assignment_completion(db, enrolled, [])
    assert completion_webhook.await_count == 1

    for score, expected, events in [(0, ["failed"], 1), (100, [], 2), (100, [], 2)]:
        assert (await grade(answer, score))["grade"] == score
        await assert_assignment_completion(db, enrolled, expected)
        assert completion_webhook.await_count == events

    await assignments.retry_assignment_submission(mock_request, uuid, regular_user, db)
    await assert_assignment_completion(db, enrolled, [])
    assert await assignments.read_user_assignment_task_submissions_me(
        mock_request, assignment_task.assignment_task_uuid, regular_user, db,
    ) is None
    assert completion_webhook.await_count == 2
    answer, retry = await hand_in([])
    assert retry.id == submitted.id
    assert retry.attempt_number == 2
    assert (await grade(answer, 100))["passed"]
    await assert_assignment_completion(db, enrolled, [])
    assert completion_webhook.await_count == 2

    await assignments.delete_assignment_submission(mock_request, regular_user.id, uuid, admin_user, db)
    await assert_assignment_completion(db, enrolled, ["incomplete", "not_submitted"])
    kept_answer = await assignments.read_user_assignment_task_submissions_me(
        mock_request, assignment_task.assignment_task_uuid, regular_user, db,
    )
    assert kept_answer.id == answer.id
    assert completion_webhook.await_count == 2


@pytest.mark.usefixtures("assignment_event_db")
@pytest.mark.parametrize("required", [True, False], ids=["required", "no-rule"])
async def test_a_retry_never_takes_a_pass_back(
    db, mock_request, course, enrolled, assignment, assignment_task, admin_user, regular_user, monkeypatch, required,
):
    from src.db.courses.certifications import CertificateUser, Certifications
    from src.services.courses import certifications
    from src.services.paths.paths import _completed_course_ids

    events = AsyncMock()
    for module in (completion, assignments, certifications):
        monkeypatch.setattr(module, "dispatch_webhooks", events)
    course_id, user_id = enrolled
    if not required:
        (await db.get(CourseCompletionRule, course_id)).required_assignment_uuids = []
    db.add(Certifications(
        course_id=course_id, certification_uuid="certification", creation_date="", update_date="",
        config={"certification_name": "Course", "certification_type": "completion"},
    ))
    assignment.allow_retries = True
    assignment.pass_threshold_percentage = 70
    (await db.exec(select(TrailStep))).one().complete = False
    await db.commit()
    uuid = assignment.assignment_uuid

    async def state():
        step = (await db.exec(select(TrailStep.complete))).one()
        status = (await db.exec(select(TrailRun.status))).one()
        certificates = (await db.exec(select(CertificateUser.user_certification_uuid))).all()
        # What a learning path counts as a finished course.
        in_path = await _completed_course_ids(
            0, user_id, [course], db, await completion.completion_results(db, [enrolled]), earned=set(),
        )
        assert in_path == ({course_id} if certificates else set())
        return step, status == StatusEnum.STATUS_COMPLETED, certificates

    async def take(score):
        answer = await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "4"})
        await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
        handed_in = await state()
        await set_teacher_score(db, mock_request, assignment_task, answer, admin_user, score)
        await assignments.grade_assignment_submission(mock_request, user_id, uuid, admin_user, db)
        return handed_in

    async def retry():
        await assignments.retry_assignment_submission(mock_request, uuid, regular_user, db)

    # Nothing to keep yet: a failed attempt opens the lesson again.
    await take(10)
    assert (await state())[2] == []
    await retry()
    assert await state() == (False, False, [])

    await take(80)
    step, completed, certificates = await state()
    assert step and completed and len(certificates) == 1
    passed = (True, True, certificates)
    completions = sum(call.kwargs["event_name"] == "course_completed" for call in events.await_args_list)

    # Retried, handed in, failed, and retried again from the failed attempt.
    for score in (10, 0):
        await retry()
        assert await state() == passed
        assert await take(score) == passed
        assert await state() == passed
    submission = (await db.exec(select(Submission))).one()
    assert (submission.attempt_number, submission.grade, submission.submission_status) == (4, 0, Status.GRADED)
    names = [call.kwargs["event_name"] for call in events.await_args_list]
    assert names.count("certificate_claimed") == 1 and "certificate_revoked" not in names
    assert names.count("course_completed") == completions

    # A teacher can still take it back, and the earlier pass goes with it.
    await assignments.delete_assignment_submission(mock_request, user_id, uuid, admin_user, db)
    assert await state() == (False, False, [])
    await take(10)
    assert (await state())[2] == []


async def test_late_blank_does_not_allow_overwriting_a_saved_legacy_grade(
    db, mock_request, regular_user, assignment, attempt,  # noqa: F811
):
    from src.db.courses.assignments import AssignmentTaskCreate, AssignmentTaskTypeEnum, AssignmentUserSubmissionCreate

    assignment.auto_grading = False
    await db.commit()
    await attempt.edit(contents={"language_id": 174, "test_cases": []})
    await attempt.save({"source_code": "console.log(42)", "language_id": 174})
    submitted = await attempt.submit()
    uuid = assignment.assignment_uuid
    await assignments.create_assignment_task(
        mock_request, uuid,
        AssignmentTaskCreate(title="Later exercise", description="", hint="", assignment_type=AssignmentTaskTypeEnum.CODE,
                             max_grade_value=100, contents=definition()),
        attempt.instructor, db,
    )
    await attempt.finalize()
    saved = await db.get(Submission, submitted.id, populate_existing=True)
    assert saved.grade_snapshot["versions"] == {}
    assert saved.grade == 0
    with pytest.raises(HTTPException) as conflict:
        await assignments.update_assignment_submission(
            mock_request, regular_user.id, uuid,
            AssignmentUserSubmissionCreate(assignment_id=assignment.id, submission_status=Status.GRADED, grade=80),
            attempt.instructor, db,
        )
    assert conflict.value.status_code == 409
    await db.refresh(saved)
    assert saved.grade == (await attempt.grade())["grade"] == 0


@pytest.mark.usefixtures("assignment_event_db")
async def test_instructor_can_update_attempt_and_finish_last_activity(
    db, mock_request, enrolled, assignment, admin_user, regular_user,
):
    from src.db.courses.assignments import AssignmentUserSubmissionCreate

    uuid = assignment.assignment_uuid
    await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    step = (await db.exec(select(TrailStep))).one()
    step.complete = False
    await db.commit()

    async def update_status(status, score):
        return await assignments.update_assignment_submission(
            mock_request, regular_user.id, uuid,
            AssignmentUserSubmissionCreate(assignment_id=assignment.id, submission_status=status, grade=score),
            admin_user, db,
        )

    await update_status(Status.GRADED, 80)
    await assert_assignment_completion(db, enrolled, ["incomplete"])
    saved = (await db.exec(select(Submission))).one()
    assert saved.grade_snapshot["grade"]["grade"] == 80

    await assignments.mark_activity_as_done_for_user(mock_request, regular_user.id, uuid, admin_user, db)
    await assert_assignment_completion(db, enrolled, [])

    await update_status(Status.SUBMITTED, 0)
    assert saved.grade_snapshot is None
    await assert_assignment_completion(db, enrolled, ["pending"])


@pytest.mark.usefixtures("assignment_event_db")
@pytest.mark.parametrize("graded", [False, True], ids=["pending", "graded"])
async def test_deleting_answer_reconciles_completion(
    db, mock_request, enrolled, assignment, assignment_task, admin_user, regular_user, graded,
):
    from src.db.courses.assignments import AssignmentTaskSubmission

    uuid = assignment.assignment_uuid
    answer = await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "4"})
    submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    if graded:
        await assignments.grade_assignment_submission(mock_request, regular_user.id, uuid, admin_user, db)
        await assert_assignment_completion(db, enrolled, [])
    else:
        await assert_assignment_completion(db, enrolled, ["pending"])

    await assignments.delete_assignment_task_submission(
        mock_request, answer.assignment_task_submission_uuid, admin_user, db,
    )
    assert await db.get(AssignmentTaskSubmission, answer.id) is None
    saved = await db.get(Submission, submitted.id)
    assert saved.submission_status == (Status.GRADED if graded else Status.SUBMITTED)
    if graded:
        assert saved.grade_snapshot["grade"]["grade"] == 0
    await assert_assignment_completion(db, enrolled, ["failed"] if graded else ["pending"])


@pytest.fixture
def judge0_transport(monkeypatch):
    from src.routers import code_execution

    monkeypatch.setattr(code_execution, "_get_judge0_config", lambda: "judge0-test")
    send = AsyncMock(return_value={"status": {"id": 3}, "stdout": "42"})
    monkeypatch.setattr(code_execution, "_submit_single", send)
    return send


async def add_code_task(db, request, assignment, teacher):
    from src.db.courses.assignments import AssignmentTaskCreate, AssignmentTaskTypeEnum

    return await assignments.create_assignment_task(
        request, assignment.assignment_uuid,
        AssignmentTaskCreate(
            title="Code", description="", hint="",
            assignment_type=AssignmentTaskTypeEnum.CODE, max_grade_value=100,
            contents={"language_id": 71, "test_cases": [{"stdin": "", "expectedStdout": "42"}]},
        ),
        teacher, db,
    )


@pytest.mark.usefixtures("assignment_event_db")
async def test_judge_outage_keeps_attempt_pending_until_manual_zero_and_successful_retry(
    db, mock_request, enrolled, assignment, assignment_task, admin_user, regular_user, judge0_transport,
):
    from src.db.courses.assignments import AssignmentTaskTypeEnum

    assignment.auto_grading = True
    assignment.allow_retries = True
    assignment.pass_threshold_percentage = 0
    await db.commit()
    uuid = assignment.assignment_uuid
    task = await assignments.update_assignment_task(
        mock_request, assignment_task.assignment_task_uuid,
        AssignmentTaskUpdate(
            assignment_type=AssignmentTaskTypeEnum.CODE,
            contents={"language_id": 71, "test_cases": [{"stdin": "", "expectedStdout": "42"}]},
        ),
        admin_user, db,
    )
    payload = {"source_code": "print(42)", "language_id": 71}
    judge0_transport.side_effect = TimeoutError("Judge0 offline")
    answer = await save_learner_answer(db, mock_request, task, regular_user, payload)
    submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    assert submitted.submission_status == Status.SUBMITTED
    assert submitted.awarded_grade is None
    await assert_assignment_completion(db, enrolled, ["pending"])

    await set_teacher_score(db, mock_request, task, answer, admin_user, 0)
    await assignments.grade_assignment_submission(mock_request, regular_user.id, uuid, admin_user, db)
    await assert_assignment_completion(db, enrolled, ["failed"])
    await assignments.retry_assignment_submission(mock_request, uuid, regular_user, db)
    await assert_assignment_completion(db, enrolled, ["incomplete", "retrying"])

    judge0_transport.side_effect = None
    await save_learner_answer(db, mock_request, task, regular_user, payload)
    submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    assert submitted.submission_status == Status.GRADED
    assert submitted.awarded_grade["grade"] == 100
    await assert_assignment_completion(db, enrolled, [])


@pytest.mark.usefixtures("assignment_event_db")
async def test_failed_regrade_rolls_back_answer_deletion(
    db, mock_request, enrolled, assignment, assignment_task, admin_user, regular_user, judge0_transport,
):
    from src.db.courses.assignments import AssignmentTaskSubmission

    uuid = assignment.assignment_uuid
    assignment.auto_grading = True
    await db.commit()
    code_task = await add_code_task(db, mock_request, assignment, admin_user)
    answer = await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "4"})
    await save_learner_answer(
        db, mock_request, code_task, regular_user, {"source_code": "print(42)", "language_id": 71},
    )
    submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    await assert_assignment_completion(db, enrolled, [])
    answer_id, answer_uuid = answer.id, answer.assignment_task_submission_uuid

    judge0_transport.side_effect = TimeoutError("Judge0 offline")
    with pytest.raises(HTTPException, match="grade could not be recalculated") as error:
        await assignments.delete_assignment_task_submission(mock_request, answer_uuid, admin_user, db)
    assert error.value.status_code == 409
    assert (await db.get(AssignmentTaskSubmission, answer_id)).task_submission == {"answer": "4"}
    assert (await db.get(Submission, submitted.id)).grade == 200
    await assert_assignment_completion(db, enrolled, [])


@pytest.fixture
def ai_grading_provider(monkeypatch, assignment_event_db):
    from unittest.mock import Mock

    from src.services.ai.grading.grader import AIGradeOutput, AITaskGrade
    from src.services.courses.activities import assignment_ai_grading

    model = AsyncMock(return_value=AIGradeOutput(
        tasks=[AITaskGrade(task_id="assignmenttask_test", score=80, feedback="Good reasoning")],
        overall_feedback="Work accepted", confidence="high", notes="",
    ))
    refund = Mock(return_value=0)
    monkeypatch.setattr(assignment_ai_grading, "grade_with_model", model)
    monkeypatch.setattr(assignment_ai_grading, "resolve_model_for_org", AsyncMock(return_value="gemini-test"))
    monkeypatch.setattr("src.services.security.rate_limiting.check_ai_rate_limit", lambda *_: (True, 60))
    monkeypatch.setattr("src.security.features_utils.usage.reserve_ai_credit", AsyncMock(return_value=1))
    monkeypatch.setattr("src.security.features_utils.usage.refund_ai_credit", refund)
    return model, refund


@pytest.mark.parametrize("automatic", [False, True], ids=["teacher-accepts-draft", "automatic"])
async def test_ai_grading_completes_required_assignment(
    db, mock_request, enrolled, assignment, assignment_task, admin_user, regular_user,
    ai_grading_provider, automatic,
):
    from src.db.courses.assignments import AIGradingModeEnum
    from src.services.courses.activities import assignment_ai_grading

    uuid = assignment.assignment_uuid
    await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "Different but valid"})
    submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    assignment.ai_grading_mode = AIGradingModeEnum.AUTO if automatic else AIGradingModeEnum.SUGGEST
    await db.commit()

    result = await assignment_ai_grading.run_ai_grading(mock_request, uuid, regular_user.id, admin_user, db)
    if automatic:
        assert result.status == "APPLIED" and result.applied_by is None
    else:
        assert result.status == "DRAFT"
        await assert_assignment_completion(db, enrolled, ["pending"])
        accepted = await assignment_ai_grading.accept_ai_grade(
            mock_request, uuid, regular_user.id, None, admin_user, db,
        )
        assert accepted["ai_grade"]["status"] == "APPLIED"
        assert accepted["ai_grade"]["applied_by"] == admin_user.id
    await assert_assignment_completion(db, enrolled, [])
    saved = await db.get(Submission, submitted.id, populate_existing=True)
    assert saved.submission_status == Status.GRADED and saved.grade_snapshot["grade"]["grade"] == 80
    assert (await assignment_ai_grading.get_ai_grade(
        mock_request, uuid, regular_user.id, admin_user, db,
    )).status == "APPLIED"


@pytest.mark.parametrize("phase", ["model", "settlement"])
async def test_ai_grading_rejects_a_draft_for_a_rejected_attempt(
    db, mock_request, enrolled, assignment, assignment_task, admin_user, regular_user,
    ai_grading_provider, assignment_event_db, monkeypatch, phase,
):
    from src.db.courses.assignment_ai_grades import AssignmentAIGrade
    from src.db.courses.assignments import AIGradingModeEnum
    from src.services.ai import metering
    from src.services.courses.activities import assignment_ai_grading

    uuid = assignment.assignment_uuid
    await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "4"})
    submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    assignment.ai_grading_mode = AIGradingModeEnum.AUTO
    await db.commit()
    model, refund = ai_grading_provider

    async def reject():
        async with assignment_event_db() as instructor_db:
            await assignments.delete_assignment_submission(mock_request, regular_user.id, uuid, admin_user, instructor_db)

    if phase == "model":
        async def grade_after_rejection(*args):
            await reject()
            return model.return_value

        model.side_effect = grade_after_rejection
    else:
        write_ledger = metering._write_ledger

        async def settle_after_rejection(meter):
            await write_ledger(meter)
            await reject()

        monkeypatch.setattr(metering, "_write_ledger", settle_after_rejection)

    with pytest.raises(HTTPException, match="changed") as error:
        await assignment_ai_grading.run_ai_grading(mock_request, uuid, regular_user.id, admin_user, db)
    assert error.value.status_code == 409
    await db.rollback()
    assert await db.get(Submission, submitted.id, populate_existing=True) is None
    assert (await db.exec(select(AssignmentAIGrade))).first() is None
    await assert_assignment_completion(db, enrolled, ["incomplete", "not_submitted"])
    if phase == "model":
        refund.assert_called_once()


async def test_ai_autograding_keeps_draft_when_code_cannot_be_verified(
    db, mock_request, enrolled, assignment, assignment_task, admin_user, regular_user,
    ai_grading_provider, judge0_transport,
):
    from src.db.courses.assignments import AIGradingModeEnum, AssignmentTaskSubmission
    from src.services.courses.activities import assignment_ai_grading

    uuid = assignment.assignment_uuid
    code_task = await add_code_task(db, mock_request, assignment, admin_user)
    answer = await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "4"})
    await save_learner_answer(
        db, mock_request, code_task, regular_user, {"source_code": "print(42)", "language_id": 71},
    )
    submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    assignment.ai_grading_mode = AIGradingModeEnum.AUTO
    await db.commit()
    judge0_transport.side_effect = [
        {"status": {"id": 3}, "stdout": "42"},
        TimeoutError("Judge0 offline"),
    ]

    with pytest.raises(HTTPException, match="AI grade could not be finalized") as error:
        await assignment_ai_grading.run_ai_grading(mock_request, uuid, regular_user.id, admin_user, db)
    assert error.value.status_code == 409
    assert judge0_transport.await_count == 2
    await assert_assignment_completion(db, enrolled, ["pending"])
    assert (await db.get(Submission, submitted.id)).grade_snapshot is None
    draft = await assignment_ai_grading.get_ai_grade(mock_request, uuid, regular_user.id, admin_user, db)
    assert draft.status == "DRAFT"
    saved_answer = await db.get(AssignmentTaskSubmission, answer.id, populate_existing=True)
    assert saved_answer.grade == answer.grade
    assert not saved_answer.manually_graded


async def test_ai_result_from_previous_attempt_is_refunded_after_retry(
    db, mock_request, enrolled, assignment, assignment_task, admin_user, regular_user,
    ai_grading_provider, assignment_event_db,
):
    from src.db.courses.assignment_ai_grades import AssignmentAIGrade
    from src.services.courses.activities import assignment_ai_grading

    uuid = assignment.assignment_uuid
    assignment.allow_retries = True
    await db.commit()
    await save_learner_answer(db, mock_request, assignment_task, regular_user, {"answer": "4"})
    submitted = await assignments.create_assignment_submission(mock_request, uuid, regular_user, db)
    await assignments.grade_assignment_submission(mock_request, regular_user.id, uuid, admin_user, db)
    await assert_assignment_completion(db, enrolled, [])
    model, refund = ai_grading_provider

    async def grade_after_retry(*args):
        async with assignment_event_db() as learner_db:
            await assignments.retry_assignment_submission(mock_request, uuid, regular_user, learner_db)
            await save_learner_answer(
                learner_db, mock_request, assignment_task, regular_user, {"answer": "Revised answer"},
            )
            await assignments.create_assignment_submission(mock_request, uuid, regular_user, learner_db)
        return model.return_value

    model.side_effect = grade_after_retry
    with pytest.raises(HTTPException, match="attempt changed") as error:
        await assignment_ai_grading.run_ai_grading(mock_request, uuid, regular_user.id, admin_user, db)
    assert error.value.status_code == 409
    refund.assert_called_once()
    current = await db.get(Submission, submitted.id, populate_existing=True)
    assert current.attempt_number == 2 and current.submission_status == Status.SUBMITTED
    assert current.grade_snapshot is None
    assert (await db.exec(select(AssignmentAIGrade))).first() is None
    await assert_assignment_completion(db, enrolled, [])
