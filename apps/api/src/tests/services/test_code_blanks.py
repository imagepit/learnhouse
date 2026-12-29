import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from sqlmodel.ext.asyncio.session import AsyncSession

import src.db.courses.peer_reviews  # noqa: F401  (registers the tables used by retry)
from src.db.courses.assignments import (
    AIGradingModeEnum,
    ASSIGNMENT_MARKDOWN_LIMIT,
    AssignmentTaskCreate,
    AssignmentTaskSubmission,
    AssignmentTaskSubmissionCreate,
    AssignmentTaskSubmissionUpdate,
    AssignmentTaskTypeEnum,
    AssignmentTaskUpdate,
    AssignmentUserSubmission,
    AssignmentUserSubmissionCreate,
    AssignmentUserSubmissionStatus,
)
from src.db.trails import Trail
from src.db.users import APITokenUser
from src.routers import code_execution
from src.services.courses.activities import assignment_ai_grading, assignments, code_blanks, code_blanks_judge0
from src.services.courses.activities.my_assignments import get_my_assignments
from src.services.courses.certifications import are_course_assignments_passed
from src.services.courses.course_gradebook import read_course_gradebook
from src.services.orgs import member_panel


def definition(**overrides):
    return {
        "format": "code_blanks",
        "language_id": 174,
        "template": 'const value: {{type}} = JSON.parse(read());\nconsole.log({{expression}})',
        "blanks": [
            {"id": "type", "mode": "exact", "answer": "unknown"},
            {"id": "expression", "mode": "behavior", "answer": "private-reference"},
        ],
        "grading_mode": "binary",
        "test_cases": [
            {"id": "text", "stdin": '"hello"', "expectedStdout": "HELLO"},
            {"id": "number", "label": "private-label", "stdin": "21", "expectedStdout": "42", "hidden": True},
        ],
        **overrides,
    }


def answer_payload(contents, type_="unknown", expression="String(value)"):
    return {
        "format": "code_blanks",
        "version": contents["version"],
        "answers": [{"id": "type", "value": type_}, {"id": "expression", "value": expression}],
    }


def blank_task(**overrides):
    return SimpleNamespace(
        contents=code_blanks.validate_definition(definition(**overrides), 100),
        max_grade_value=100, org_id=1, course_id=2,
    )


@pytest.mark.parametrize("changes", [
    {"template": None},
    {"template": "{{type}} {{type}}"},
    {"blanks": []},
    {"blanks": [False, False]},
    {"blanks": [{"id": "type", "mode": "exact", "answer": ""}, {"id": "expression", "mode": "behavior"}]},
    {"language_id": True},
    {"grading_mode": "client_results"},
    {"test_cases": []},
    {"test_cases": [False]},
    {"test_cases": [{"id": "x", "weight": 0}]},
    {"test_cases": [{"id": "x", "stdin": 1}]},
])
def test_invalid_definitions_are_rejected(changes):
    with pytest.raises(HTTPException) as error:
        code_blanks.validate_definition(definition(**changes), 100)
    assert error.value.status_code == 422


@pytest.mark.parametrize("answers", [
    {},
    [{"id": "missing", "value": ""}],
    [{"id": "type", "value": ""}, {"id": "type", "value": ""}],
    [{"id": "type", "value": "a" * 257}],
    [{"id": "type", "value": "foo\nbar"}],
    [{"id": "type"}],
    [False],
])
def test_bad_answer_shape_is_rejected_even_as_draft(answers):
    contents = code_blanks.validate_definition(definition(), 100)
    payload = {**answer_payload(contents), "answers": answers}
    with pytest.raises(HTTPException) as error:
        code_blanks.validate_submission(contents, payload, 100)
    assert error.value.status_code == 422


def test_version_accounts_for_formal_language_points_and_private_tests():
    contents = code_blanks.validate_definition(definition(), 100)
    same = code_blanks.validate_definition(
        definition(run_on_student_pc=True, version="client supplied", version_salt="client supplied"),
        100, contents,
    )
    assert same["version"] == contents["version"]
    assert same["version_salt"] == contents["version_salt"]
    assert code_blanks.validate_definition(definition(language_id=74), 100, contents)["version"] != contents["version"]
    assert code_blanks.validate_definition(definition(), 50, contents)["version"] != contents["version"]
    private_test_changed = definition()
    private_test_changed["test_cases"][1]["expectedStdout"] = "84"
    assert code_blanks.validate_definition(private_test_changed, 100, contents)["version"] != contents["version"]


@pytest.fixture
def judge(monkeypatch):
    async def run(_config, _language_id, _source_code, stdin):
        return {"status": {"id": 3}, "stdout": {"21": "42\n", '"hello"': "HELLO\n"}[stdin]}

    submit = AsyncMock(side_effect=run)
    verify = AsyncMock()
    load = Mock(return_value="dedicated")
    monkeypatch.setattr(code_blanks_judge0, "load_config", load)
    monkeypatch.setattr(code_blanks_judge0, "_verify_typescript_language", verify)
    monkeypatch.setattr(code_blanks_judge0, "_submit_queued", submit)
    return SimpleNamespace(submit=submit, verify=verify, load=load, run=run)


async def test_grading_ignores_client_code_language_snapshot_and_practice(judge):
    task = blank_task()
    submission = SimpleNamespace(task_submission={
        **answer_payload(task.contents, expression="typeof value === 'string' ? value.toUpperCase() : Number(value) * 2"),
        "source_code": "fake source",
        "language_id": 71,
        "org_id": 3,
        "course_id": 4,
        "snapshot": {"template": "fake source"},
        "results": [{"passed": False}],
    })
    assert await assignments._grade_code_task_async(task, submission) == 100
    judge.load.assert_called_once_with(task.org_id, task.course_id)
    judge.verify.assert_awaited_once_with("dedicated", 174)
    sent = [call.args for call in judge.submit.await_args_list]
    assert {item[3] for item in sent} == {'"hello"', "21"}
    assert all(item[1] == 174 and "const value: unknown" in item[2] and "fake source" not in item[2] for item in sent)


async def test_exact_blank_ignores_outer_whitespace_without_changing_source_or_answers(judge):
    task = blank_task(blanks=[
        {"id": "type", "mode": "exact", "answer": "\tunknown "},
        {"id": "expression", "mode": "behavior"},
    ])
    contents = task.contents
    value = "  unknown\t "
    payload = answer_payload(contents, type_=value)
    saved_payload = code_blanks.validate_submission(contents, payload, 100, final=True)
    submission = SimpleNamespace(task_submission=saved_payload)

    assert await assignments._grade_code_task_async(task, submission) == 100
    assert contents["blanks"][0]["answer"] == "\tunknown "
    assert payload["answers"][0]["value"] == saved_payload["answers"][0]["value"] == value
    expected_source = f"const value: {value} = JSON.parse(read());\nconsole.log(String(value))"
    assert [call.args[2] for call in judge.submit.await_args_list] == [expected_source, expected_source]


@pytest.mark.parametrize("value", ["", " \t ", " UNKNOWN\t"])
async def test_unanswered_or_case_mismatched_exact_blanks_score_zero(judge, value):
    task = blank_task()
    submission = SimpleNamespace(task_submission=answer_payload(task.contents, type_=value))
    assert await assignments._grade_code_task_async(task, submission) == 0
    judge.load.assert_not_called()
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()


@pytest.mark.parametrize(("keyword", "end", "grade"), [
    ("class", ";", 100),
    (" class ", ";", 100),
    ("Class", ";", 0),
    ("class", "", 0),
    ("class", "；", 0),
])
async def test_exact_only_blanks_are_graded_in_any_language_without_running(judge, keyword, end, grade):
    task = blank_task(
        language_id=62,
        template='public {{keyword}} Main {\n  static { System.out.println("ok"){{end}} }\n}',
        blanks=[
            {"id": "keyword", "mode": "exact", "answer": "class"},
            {"id": "end", "mode": "exact", "answer": ";"},
        ],
    )
    submission = SimpleNamespace(task_submission={
        "format": "code_blanks",
        "version": task.contents["version"],
        "answers": [{"id": "keyword", "value": keyword}, {"id": "end", "value": end}],
    })
    assert await assignments._grade_code_task_async(task, submission) == grade
    judge.load.assert_not_called()
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()


@pytest.mark.parametrize("failure", ["unsupported", "offline"])
async def test_unavailable_judge_leaves_grade_undetermined(judge, failure):
    task = blank_task()
    submission = SimpleNamespace(task_submission=answer_payload(task.contents))
    if failure == "unsupported":
        judge.verify.side_effect = ValueError("Unsupported language")
    else:
        judge.verify.side_effect = HTTPException(503, "Unavailable")
    assert await assignments._grade_code_task_async(task, submission) is None
    judge.submit.assert_not_awaited()


@pytest.mark.parametrize("result", [
    pytest.param(TimeoutError(), id="poll-deadline"),
    pytest.param({"status": {"id": 1}}, id="in-queue"),
    pytest.param({"status": {"id": 2}}, id="processing"),
    pytest.param({"status": {"id": 13}}, id="internal-error"),
    pytest.param({"status": {"id": 14}}, id="exec-format-error"),
    pytest.param({"status": {"id": 25}}, id="unknown-status"),
    pytest.param({"status": {}}, id="missing-status"),
    pytest.param({"status": {"id": "3"}}, id="non-integer-status"),
    pytest.param({"status": {"id": True}}, id="boolean-status"),
    pytest.param({"status": {"id": 3}, "stdout": 42}, id="invalid-output"),
])
async def test_one_unexecuted_test_defers_the_whole_code_blank_grade(judge, result):
    task = blank_task(grading_mode="equal_weight")
    submission = SimpleNamespace(task_submission=answer_payload(task.contents))
    judge.submit.side_effect = [{"status": {"id": 3}, "stdout": "HELLO"}, result]

    assert await assignments._grade_code_task_async(task, submission) is None
    assert judge.submit.await_count == 2


@pytest.mark.parametrize("status_id", range(3, 13))
async def test_finished_code_blank_verdicts_score_instead_of_deferring(judge, status_id):
    task = blank_task(grading_mode="equal_weight")
    submission = SimpleNamespace(task_submission=answer_payload(task.contents))
    # An accepted run must match stdout. Execution failures score zero even
    # when they already printed the expected output before failing.
    stdout = "wrong" if status_id == 3 else "42"
    judge.submit.side_effect = [
        {"status": {"id": 3}, "stdout": "HELLO \t\r\n\r\n"},
        {"status": {"id": status_id}, "stdout": stdout},
    ]

    assert await assignments._grade_code_task_async(task, submission) == 50


async def test_code_blank_custom_weights_count_accepted_empty_output(judge):
    task = blank_task(grading_mode="custom_weights", test_cases=[
        {"id": "empty", "stdin": "", "expectedStdout": "", "weight": 2},
        {"id": "number", "stdin": "21", "expectedStdout": "42", "weight": 3},
    ])
    submission = SimpleNamespace(task_submission=answer_payload(task.contents))
    judge.submit.side_effect = [
        {"status": {"id": 3}, "stdout": None},
        {"status": {"id": 6}, "stdout": None},
    ]

    assert await assignments._grade_code_task_async(task, submission) == 40


@pytest.fixture
async def attempt(monkeypatch, db, assignment, assignment_task, course, regular_user, admin_user, mock_request):
    trail = Trail(
        org_id=course.org_id, user_id=regular_user.id, trail_uuid="code-blanks-trail",
        creation_date=str(datetime.now()), update_date=str(datetime.now()),
    )
    assignment.auto_grading = True
    assignment.allow_retries = True
    assignment.show_correct_answers = True
    db.add(trail)
    await db.commit()

    async def roles(_request, user_id, action, *_args):
        return action == "read" or user_id == admin_user.id

    monkeypatch.setattr(assignments, "authorization_verify_based_on_roles", roles)
    for name in ("authorize_assignment_access", "check_resource_access", "verify_activity_reader_access",
                 "track", "dispatch_webhooks", "is_course_fully_completed",
                 "check_course_completion_and_create_certificate"):
        monkeypatch.setattr(assignments, name, AsyncMock())
    audit = AsyncMock()
    reconciled = AsyncMock()
    monkeypatch.setattr(assignments, "record_audit_event", audit)
    monkeypatch.setattr(assignments, "_reconcile_certificate_after_grade_change", reconciled)
    monkeypatch.setattr(assignments, "check_trail_presence", AsyncMock(return_value=trail))
    monkeypatch.setattr(assignments, "index_activity", lambda _: None)

    async def edit(**changes):
        return await assignments.update_assignment_task(
            mock_request, assignment_task.assignment_task_uuid,
            AssignmentTaskUpdate(**changes), admin_user, db,
        )

    created = await edit(assignment_type=AssignmentTaskTypeEnum.CODE, contents=definition())

    async def save(payload, user=regular_user, **fields):
        return await assignments.handle_assignment_task_submission(
            mock_request, assignment_task.assignment_task_uuid,
            AssignmentTaskSubmissionUpdate(task_submission=payload, **fields), user, db,
        )

    async def submit():
        return await assignments.create_assignment_submission(
            mock_request, assignment.assignment_uuid, regular_user, db,
        )

    async def grade():
        return await assignments.get_grade_assignment_submission(
            mock_request, regular_user.id, assignment.assignment_uuid, regular_user, db,
        )

    async def read(user=regular_user):
        tasks = await assignments.read_assignment_tasks(mock_request, assignment.assignment_uuid, user, db)
        return tasks[0].contents

    async def finalize():
        return await assignments.grade_assignment_submission(
            mock_request, regular_user.id, assignment.assignment_uuid, admin_user, db,
        )

    return SimpleNamespace(
        task=created, audit=audit, reconciled=reconciled, edit=edit, save=save, submit=submit,
        grade=grade, read=read, finalize=finalize, instructor=admin_user,
    )


@pytest.mark.parametrize("dedicated_enabled", [False, True])
@pytest.mark.parametrize("shared_enabled", [False, True])
@pytest.mark.parametrize("use_blanks", [False, True], ids=["ordinary-code", "code-blanks"])
async def test_assignment_grading_uses_only_its_configured_judge(
    attempt, judge, course, monkeypatch, dedicated_enabled, shared_enabled, use_blanks,
):
    if not dedicated_enabled:
        judge.load.side_effect = ValueError("Dedicated grading unavailable")
    common_config = Mock(return_value="shared")
    if not shared_enabled:
        common_config.side_effect = HTTPException(503, "Shared grading unavailable")
    common_submit = AsyncMock(return_value={"status": {"id": 3}, "stdout": "42"})
    monkeypatch.setattr(code_execution, "_get_judge0_config", common_config)
    monkeypatch.setattr(code_execution, "_submit_single", common_submit)

    if use_blanks:
        payload = answer_payload(attempt.task.contents)
    else:
        await attempt.edit(contents={
            "language_id": 71, "test_cases": [{"stdin": "21", "expectedStdout": "42"}],
        })
        payload = {"source_code": "print(int(input()) * 2)", "language_id": 71}

    await attempt.save(payload)
    handed_in = await attempt.submit()
    enabled = dedicated_enabled if use_blanks else shared_enabled
    if enabled:
        assert handed_in.submission_status == AssignmentUserSubmissionStatus.GRADED
        assert (await attempt.grade())["grade"] == 100
    else:
        assert handed_in.submission_status == AssignmentUserSubmissionStatus.SUBMITTED

    if use_blanks:
        judge.load.assert_called_once_with(course.org_id, course.id)
        assert judge.verify.await_count == int(dedicated_enabled)
        assert judge.submit.await_count == (2 if dedicated_enabled else 0)
        common_config.assert_not_called()
        common_submit.assert_not_awaited()
        if not dedicated_enabled:
            assert await attempt.grade() == {"finalized": False, "reason": "judge0_unavailable"}
    else:
        common_config.assert_called_once_with()
        if shared_enabled:
            common_submit.assert_awaited_once_with("shared", 71, payload["source_code"], "21")
        else:
            common_submit.assert_not_awaited()
        judge.load.assert_not_called()
        judge.verify.assert_not_awaited()
        judge.submit.assert_not_awaited()


async def test_shared_judge_config_error_leaves_ordinary_code_pending(attempt, judge, monkeypatch):
    shared_config = Mock(side_effect=ValueError("Invalid shared grading configuration"))
    shared_submit = AsyncMock()
    monkeypatch.setattr(code_execution, "_get_judge0_config", shared_config)
    monkeypatch.setattr(code_execution, "_submit_single", shared_submit)
    await attempt.edit(contents={
        "language_id": 71, "test_cases": [{"stdin": "", "expectedStdout": "42"}],
    })
    await attempt.save({"source_code": "print(42)", "language_id": 71})

    handed_in = await attempt.submit()

    assert handed_in.submission_status == AssignmentUserSubmissionStatus.SUBMITTED
    shared_config.assert_called_once_with()
    shared_submit.assert_not_awaited()
    judge.load.assert_not_called()
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()


def assert_redacted(contents):
    assert contents["language_id"] == 174
    assert "grading_mode" not in contents
    serialized = json.dumps(contents)
    for secret in ("unknown", "private-reference", "private-label", "version_salt", '"42"'):
        assert secret not in serialized
    assert contents["blanks"] == [{"id": "type"}, {"id": "expression"}]
    assert len(contents["test_cases"]) == 1


async def test_drafts_submission_validation_redaction_and_grade_survive_edit(
    attempt, judge, db, course, regular_user
):
    contents = attempt.task.contents
    assert_redacted(await attempt.read())
    assert (await attempt.read(attempt.instructor))["blanks"][0]["answer"] == "unknown"

    with pytest.raises(HTTPException) as error:
        await attempt.submit()
    assert error.value.status_code == 422
    payload = answer_payload(contents)
    await attempt.save({**payload, "answers": payload["answers"][:1]})
    with pytest.raises(HTTPException) as error:
        await attempt.submit()
    assert error.value.status_code == 422
    with pytest.raises(HTTPException) as error:
        await attempt.save({**payload, "version": "stale"})
    assert error.value.status_code == 409

    submitted = await attempt.save({**payload, "source_code": "tampered", "snapshot": {"template": "tampered"}})
    assert submitted.task_submission["snapshot"]["template"] == contents["template"]
    assert "tampered" not in json.dumps(submitted.task_submission)
    handed_in = await attempt.submit()
    assert handed_in.submission_status == AssignmentUserSubmissionStatus.GRADED
    assert handed_in.awarded_grade == {
        "grade": 100, "max_grade": 100, "percentage": 100, "passed": True, "passing_threshold": 50,
    }
    assert_redacted(await attempt.read())
    before = await attempt.grade()
    assert before["grade"] == before["max_grade"] == 100
    audit = attempt.audit.await_args_list[0].kwargs["metadata"]["code_blanks"][attempt.task.assignment_task_uuid]
    assert audit["answers"] == payload["answers"]
    assert "private-reference" not in json.dumps(audit)

    updated = await attempt.edit(max_grade_value=300, contents=definition(language_id=74))
    assert updated.contents["version"] != contents["version"]
    assert await attempt.grade() == before
    assert await are_course_assignments_passed(regular_user.id, course.id, db)
    gradebook = await read_course_gradebook(course, db)
    assert gradebook.learners[0].results[0].display_grade == "100/100"
    attempt.reconciled.assert_not_awaited()
    assert judge.submit.await_count == 2


async def test_unavailable_judge_keeps_code_blanks_pending_even_with_auto_ai(
    attempt, judge, db, assignment, monkeypatch,
):
    schedule = Mock()
    monkeypatch.setattr(assignment_ai_grading, "schedule_auto_ai_grading", schedule)
    assignment.ai_grading_mode = AIGradingModeEnum.AUTO
    await db.commit()
    await attempt.save(answer_payload(attempt.task.contents))
    judge.verify.side_effect = ValueError("No TypeScript")
    assert (await attempt.submit()).submission_status == AssignmentUserSubmissionStatus.SUBMITTED
    schedule.assert_not_called()
    assert await attempt.grade() == {"finalized": False, "reason": "judge0_unavailable"}


@pytest.mark.parametrize("auto_grading", [False, True], ids=["instructor-first", "auto-first"])
async def test_recovered_judge_never_resends_pending_attempt_and_can_grade_retry(
    attempt, judge, db, engine, assignment, course, mock_request, regular_user, monkeypatch, auto_grading,
):
    assignment.auto_grading = auto_grading
    await db.commit()
    judge.submit.side_effect = TimeoutError
    draft = await attempt.save(answer_payload(attempt.task.contents))
    submitted = await attempt.submit()
    assert submitted.submission_status == AssignmentUserSubmissionStatus.SUBMITTED
    if not auto_grading:
        with pytest.raises(HTTPException) as error:
            await attempt.finalize()
        assert error.value.status_code == 409
    assert judge.submit.await_count == 2
    async with AsyncSession(engine, expire_on_commit=False) as reader:
        stored = await reader.get(AssignmentTaskSubmission, draft.id)
        assert stored.task_submission["grading_pending_reason"] == "judge0_unavailable"

    judge.submit.side_effect = judge.run
    judge.load.reset_mock()
    judge.verify.reset_mock()
    judge.submit.reset_mock()

    pending = await db.get(AssignmentUserSubmission, submitted.id)
    assert await assignments._apply_grade_and_finalize(
        assignment, course, regular_user.id, pending, db, auto_graded=True,
    ) == {"finalized": False, "reason": "code_unverifiable"}
    assert pending.submission_status == AssignmentUserSubmissionStatus.SUBMITTED

    with pytest.raises(HTTPException) as error:
        await attempt.finalize()
    assert error.value.status_code == 409
    assert await attempt.grade() == {"finalized": False, "reason": "judge0_unavailable"}

    scored = await attempt.save(
        {}, attempt.instructor, grade=37, manually_graded=True,
        assignment_task_submission_uuid=draft.assignment_task_submission_uuid,
    )
    assert scored.manually_graded
    assert "grading_pending_reason" not in scored.task_submission
    final = await attempt.finalize()
    assert final["grade"] == (await attempt.grade())["grade"] == 37
    judge.load.assert_not_called()
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()

    assignment.auto_grading = True
    await db.commit()
    monkeypatch.setattr(assignments, "revoke_user_certificate", AsyncMock())
    monkeypatch.setattr(assignments, "sync_trailrun_status", AsyncMock())
    await assignments.retry_assignment_submission(
        mock_request, assignment.assignment_uuid, regular_user, db,
    )
    await attempt.save(answer_payload(attempt.task.contents))
    retry = await attempt.submit()
    assert retry.attempt_number == submitted.attempt_number + 1
    assert retry.submission_status == AssignmentUserSubmissionStatus.GRADED
    assert (await attempt.grade())["grade"] == 100
    assert judge.submit.await_count == 2


async def test_pending_blank_prevents_finalization_from_contacting_a_sibling_judge(
    attempt, judge, assignment, db, regular_user, mock_request, monkeypatch,
):
    await attempt.edit(contents={
        "language_id": 71, "test_cases": [{"stdin": "21", "expectedStdout": "42"}],
    })
    await attempt.save({"source_code": "print(42)", "language_id": 71})
    later_task = await assignments.create_assignment_task(
        mock_request, assignment.assignment_uuid,
        AssignmentTaskCreate(
            title="TypeScript", description="", hint="", assignment_type=AssignmentTaskTypeEnum.CODE,
            max_grade_value=100, contents=definition(),
        ),
        attempt.instructor, db,
    )
    await assignments.handle_assignment_task_submission(
        mock_request, later_task.assignment_task_uuid,
        AssignmentTaskSubmissionUpdate(task_submission=answer_payload(later_task.contents)),
        regular_user, db,
    )
    common_submit = AsyncMock(return_value={"status": {"id": 3}, "stdout": "42"})
    monkeypatch.setattr(code_execution, "_get_judge0_config", Mock(return_value="shared"))
    monkeypatch.setattr(code_execution, "_submit_single", common_submit)
    judge.verify.side_effect = TimeoutError
    assert (await attempt.submit()).submission_status == AssignmentUserSubmissionStatus.SUBMITTED
    assert common_submit.await_count == 1

    judge.verify.side_effect = None
    judge.load.reset_mock()
    judge.verify.reset_mock()
    common_submit.reset_mock()
    with pytest.raises(HTTPException) as error:
        await attempt.finalize()

    assert error.value.status_code == 409
    assert await attempt.grade() == {"finalized": False, "reason": "judge0_unavailable"}
    common_submit.assert_not_awaited()
    judge.load.assert_not_called()
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()


@pytest.mark.parametrize("switch_to_full_code", [False, True])
async def test_ai_cannot_grade_a_code_blank_submission(
    attempt, judge, db, assignment, regular_user, mock_request, monkeypatch, switch_to_full_code,
):
    monkeypatch.setattr(assignment_ai_grading, "enforce_ai_rate_limit", Mock())
    meter = AsyncMock(side_effect=AssertionError("AI grading should not reserve credits"))
    monkeypatch.setattr(assignment_ai_grading.metering, "start", meter)
    await attempt.save(answer_payload(attempt.task.contents))
    judge.verify.side_effect = ValueError("No TypeScript")
    await attempt.submit()
    if switch_to_full_code:
        await attempt.edit(contents={"language_id": 74, "test_cases": []})
    with pytest.raises(HTTPException) as error:
        await assignment_ai_grading.run_ai_grading(
            mock_request, assignment.assignment_uuid, regular_user.id, attempt.instructor, db,
        )
    assert error.value.status_code == 400
    assert "code blanks" in error.value.detail
    meter.assert_not_awaited()


async def test_stale_draft_requires_new_version_and_pending_attempt_can_be_manually_graded(attempt, judge):
    contents = attempt.task.contents
    await attempt.save(answer_payload(contents))
    edited = await attempt.edit(contents=definition(language_id=74))
    with pytest.raises(HTTPException) as error:
        await attempt.submit()
    assert error.value.status_code == 409
    drafted = await attempt.save(answer_payload(edited.contents))
    judge.verify.side_effect = ValueError("No TypeScript")
    assert (await attempt.submit()).submission_status == AssignmentUserSubmissionStatus.SUBMITTED
    assert await attempt.grade() == {"finalized": False, "reason": "judge0_unavailable"}

    await attempt.edit(contents=definition(language_id=175), max_grade_value=50)
    judge.verify.side_effect = None
    judge.verify.reset_mock()
    judge.load.reset_mock()
    assert await attempt.grade() == {"finalized": False, "reason": "version_changed"}
    with pytest.raises(HTTPException) as error:
        await attempt.finalize()
    assert error.value.status_code == 409
    scored = await attempt.save(
        {"source_code": "tampered"}, attempt.instructor, grade=80, manually_graded=True,
        assignment_task_submission_uuid=drafted.assignment_task_submission_uuid,
    )
    assert scored.task_submission["answers"] == drafted.task_submission["answers"]
    final = await attempt.finalize()
    assert final["grade"] == 80
    assert final["max_grade"] == 100
    judge.load.assert_not_called()
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()


async def test_zero_point_code_blanks_do_not_block_certification(attempt, judge, db, course, regular_user):
    edited = await attempt.edit(max_grade_value=0)
    await attempt.save(answer_payload(edited.contents))
    assert (await attempt.submit()).submission_status == AssignmentUserSubmissionStatus.GRADED
    assert await are_course_assignments_passed(regular_user.id, course.id, db)
    judge.submit.assert_not_awaited()


async def test_only_code_tasks_accept_blank_definitions(attempt, assignment, mock_request, db):
    async def create(kind):
        task = AssignmentTaskCreate(
            title="TypeScript", description="", hint="", assignment_type=kind, contents=definition(),
        )
        return await assignments.create_assignment_task(
            mock_request, assignment.assignment_uuid, task, attempt.instructor, db,
        )

    with pytest.raises(HTTPException) as invalid:
        await create(AssignmentTaskTypeEnum.FORM)
    assert invalid.value.status_code == 422
    with pytest.raises(HTTPException) as invalid_edit:
        await attempt.edit(assignment_type=AssignmentTaskTypeEnum.FORM)
    assert invalid_edit.value.status_code == 422
    created = await create(AssignmentTaskTypeEnum.CODE)
    assert created.contents["version"]
    await assignments.delete_assignment_task(mock_request, created.assignment_task_uuid, attempt.instructor, db)


async def test_no_grading_stale_answers(judge):
    task = blank_task()
    submission = SimpleNamespace(task_submission={**answer_payload(task.contents), "version": "old"})
    assert await assignments._grade_code_task_async(task, submission) is None
    judge.load.assert_not_called()
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()


async def test_manual_grading_requires_submission_and_respects_original_points(attempt, judge):
    payload = answer_payload(attempt.task.contents)
    draft = await attempt.save(payload)

    async def score(points):
        return await attempt.save(
            {}, attempt.instructor, grade=points, manually_graded=True,
            assignment_task_submission_uuid=draft.assignment_task_submission_uuid,
        )

    with pytest.raises(HTTPException) as early:
        await score(90)
    assert early.value.status_code == 409
    judge.verify.side_effect = ValueError("No TypeScript")
    await attempt.submit()
    with pytest.raises(HTTPException) as late:
        await attempt.save(payload)
    assert late.value.status_code == 403
    await attempt.edit(max_grade_value=200)
    with pytest.raises(HTTPException) as excessive:
        await score(101)
    assert excessive.value.status_code == 422
    await score(100)
    assert await attempt.grade() == {"finalized": False, "reason": "instructor_review"}


async def test_learner_cannot_overwrite_another_users_code_blank_draft(attempt, db):
    original = await attempt.save(answer_payload(attempt.task.contents), attempt.instructor)

    with pytest.raises(HTTPException) as error:
        await attempt.save(
            answer_payload(attempt.task.contents, expression="0"),
            assignment_task_submission_uuid=original.assignment_task_submission_uuid,
        )

    assert error.value.status_code == 403
    assert error.value.detail == "You can only update your own submissions."
    stored = await db.get(AssignmentTaskSubmission, original.id)
    assert stored.user_id == attempt.instructor.id
    assert stored.task_submission == original.task_submission


async def test_handed_in_code_blanks_cannot_be_saved_by_token_or_deleted_by_instructor(
    attempt, judge, db, course, regular_user, mock_request,
):
    draft = await attempt.save(answer_payload(attempt.task.contents))
    handed_in = await attempt.submit()
    assert handed_in.submission_status == AssignmentUserSubmissionStatus.GRADED

    token = APITokenUser(org_id=course.org_id, rights={"assignments": {"action_create": True}})
    with pytest.raises(HTTPException) as save_error:
        await assignments.handle_assignment_task_submission(
            mock_request, attempt.task.assignment_task_uuid,
            AssignmentTaskSubmissionUpdate(
                task_submission=answer_payload(attempt.task.contents, expression="0"),
            ),
            token, db, on_behalf_of_user_id=regular_user.id,
        )
    assert save_error.value.status_code == 409
    assert save_error.value.detail == "This attempt has already been handed in."

    with pytest.raises(HTTPException) as delete_error:
        await assignments.delete_assignment_task_submission(
            mock_request, draft.assignment_task_submission_uuid, attempt.instructor, db,
        )
    assert delete_error.value.status_code == 409
    assert delete_error.value.detail == "Reject the whole attempt to remove its submitted answers."
    stored = await db.get(AssignmentTaskSubmission, draft.id)
    assert stored.task_submission == draft.task_submission
    assert stored.grade == 100
    assert (await attempt.grade())["grade"] == 100


async def test_legacy_update_endpoint_rejects_code_blank_submissions(attempt, db, mock_request):
    draft = await attempt.save(answer_payload(attempt.task.contents))
    update = AssignmentTaskSubmissionCreate.model_validate(draft, update={
        "task_submission": {"source_code": "console.log(0)"}, "grade": 100,
    })

    with pytest.raises(HTTPException) as error:
        await assignments.update_assignment_task_submission(
            mock_request, draft.assignment_task_submission_uuid, update, attempt.instructor, db,
        )

    assert error.value.status_code == 409
    assert error.value.detail == "Use the assignment task submission endpoint for code blanks."
    stored = await db.get(AssignmentTaskSubmission, draft.id)
    assert stored.task_submission == draft.task_submission
    assert stored.grade == 0


@pytest.mark.parametrize("has_draft", [False, True])
async def test_code_blank_answers_are_rejected_after_switch_to_full_code(attempt, db, has_draft):
    payload = answer_payload(attempt.task.contents)
    draft = await attempt.save(payload) if has_draft else None
    await attempt.edit(contents={"language_id": 174, "test_cases": []})

    with pytest.raises(HTTPException) as save_error:
        await attempt.save(payload)
    assert save_error.value.status_code == 409
    assert save_error.value.detail == "Reload the task and review the current format."

    if draft is not None:
        with pytest.raises(HTTPException) as submit_error:
            await attempt.submit()
        assert submit_error.value.status_code == 409
        assert submit_error.value.detail == "Reload and save answers for the current task format."
        stored = await db.get(AssignmentTaskSubmission, draft.id)
        assert stored.task_submission == draft.task_submission
    attempt.audit.assert_not_awaited()


async def test_my_assignments_uses_awarded_grade_after_points_change(
    attempt, judge, db, course, regular_user, monkeypatch,
):
    await attempt.save(answer_payload(attempt.task.contents))
    await attempt.submit()
    await attempt.edit(max_grade_value=250)

    detail = await attempt.grade()
    assert detail["passed"] and detail["percentage"] == 100
    [item] = await get_my_assignments(regular_user, course.org_id, db)
    assert item.grade.model_dump() == {
        key: detail[key] for key in ("display_grade", "percentage", "passed")
    }
    monkeypatch.setattr(member_panel, "_require_panel_access", AsyncMock())
    panel = await member_panel.get_member_assignments(course.org_id, regular_user.id, attempt.instructor, db)
    assert panel["items"][0]["grade"] == {
        "display": detail["display_grade"], "percentage": 100, "passed": True,
    }


@pytest.mark.parametrize("change", [{"grade": 30}, {"submission_status": "SUBMITTED"}])
async def test_instructor_update_cannot_bypass_finalized_grade(
    attempt, judge, db, assignment, regular_user, mock_request, change,
):
    await attempt.save(answer_payload(attempt.task.contents))
    await attempt.submit()
    before = await attempt.grade()
    with pytest.raises(HTTPException) as conflict:
        await assignments.update_assignment_submission(
            mock_request, regular_user.id, assignment.assignment_uuid,
            AssignmentUserSubmissionCreate(assignment_id=assignment.id, **change),
            attempt.instructor, db,
        )
    assert conflict.value.status_code == 409
    assert await attempt.grade() == before


async def test_refinalizing_after_removing_last_blank_replaces_saved_grade(
    attempt, judge, db, assignment, mock_request, regular_user, course,
):
    await attempt.save(answer_payload(attempt.task.contents))
    short = await assignments.create_assignment_task(
        mock_request, assignment.assignment_uuid,
        AssignmentTaskCreate(
            title="Sum", description="", hint="", assignment_type=AssignmentTaskTypeEnum.SHORT_ANSWER,
            max_grade_value=100, contents={"correct_answers": ["5"], "match_mode": "exact"},
        ),
        attempt.instructor, db,
    )
    await assignments.handle_assignment_task_submission(
        mock_request, short.assignment_task_uuid,
        AssignmentTaskSubmissionUpdate(task_submission={"answer": "4"}), regular_user, db,
    )
    await attempt.submit()
    before = await attempt.grade()
    assert before["passed"] and before["max_grade"] == 200
    await assignments.delete_assignment_task(
        mock_request, attempt.task.assignment_task_uuid, attempt.instructor, db,
    )
    # A task edit alone must not change the grade. An explicit finalization must.
    assert await attempt.grade() == before
    final = await attempt.finalize()
    assert (final["grade"], final["max_grade"], final["passed"]) == (0, 100, False)
    saved = await attempt.grade()
    assert (saved["grade"], saved["max_grade"], saved["passed"]) == (0, 100, False)
    assert not await are_course_assignments_passed(regular_user.id, course.id, db)


@pytest.mark.parametrize("original_blank", [True, False])
async def test_blank_added_after_hand_in_does_not_count_against_the_learner(
    attempt, judge, db, assignment, mock_request, original_blank,
):
    assignment.auto_grading = False
    await db.commit()
    if original_blank:
        await attempt.save(answer_payload(attempt.task.contents))
    else:
        await attempt.edit(
            assignment_type=AssignmentTaskTypeEnum.SHORT_ANSWER,
            contents={"correct_answers": ["5"], "match_mode": "exact"},
        )
        await attempt.save({"answer": "5"})
    await attempt.submit()
    await assignments.create_assignment_task(
        mock_request, assignment.assignment_uuid,
        AssignmentTaskCreate(
            title="New", description="", hint="", assignment_type=AssignmentTaskTypeEnum.CODE,
            max_grade_value=150, contents=definition(),
        ),
        attempt.instructor, db,
    )
    final = await attempt.finalize()
    for grade in (final, await attempt.grade()):
        assert (grade["grade"], grade["max_grade"], grade["passed"]) == (100, 100, True)
        assert [t["assignment_task_uuid"] for t in grade["tasks"]] == [attempt.task.assignment_task_uuid]


async def test_hand_in_rejects_blank_draft_after_switch_to_short_answer(attempt, judge):
    await attempt.save(answer_payload(attempt.task.contents))
    await attempt.edit(
        assignment_type=AssignmentTaskTypeEnum.SHORT_ANSWER,
        contents={"correct_answers": ["5"], "match_mode": "exact"},
    )
    with pytest.raises(HTTPException) as conflict:
        await attempt.submit()
    assert conflict.value.status_code == 409
    attempt.audit.assert_not_awaited()
    await attempt.save({"answer": "5"})
    assert (await attempt.submit()).grade == 100


async def test_same_version_regrade_recalculates_normal_task_and_keeps_code_blank_points(
    attempt, judge, db, assignment, course, regular_user, mock_request,
):
    code_draft = await attempt.save(answer_payload(attempt.task.contents))
    short_task = await assignments.create_assignment_task(
        mock_request, assignment.assignment_uuid,
        AssignmentTaskCreate(
            title="Sum", description="", hint="", assignment_type=AssignmentTaskTypeEnum.SHORT_ANSWER,
            max_grade_value=25, contents={"correct_answers": ["5"], "match_mode": "exact"},
        ),
        attempt.instructor, db,
    )
    short_draft = await assignments.handle_assignment_task_submission(
        mock_request, short_task.assignment_task_uuid,
        AssignmentTaskSubmissionUpdate(task_submission={"answer": "4"}), regular_user, db,
    )
    handed_in = await attempt.submit()
    assert handed_in.submission_status == AssignmentUserSubmissionStatus.GRADED
    assert (await attempt.grade())["grade"] == 100
    judge.verify.reset_mock()
    judge.submit.reset_mock()

    await assignments.update_assignment_task(
        mock_request, short_task.assignment_task_uuid,
        AssignmentTaskUpdate(contents={"correct_answers": ["4"], "match_mode": "exact"}),
        attempt.instructor, db,
    )

    result = await attempt.grade()
    assert result["grade"] == result["max_grade"] == 125
    code_row = await db.get(AssignmentTaskSubmission, code_draft.id)
    short_row = await db.get(AssignmentTaskSubmission, short_draft.id)
    assert code_row.grade == 100
    assert code_row.task_submission == code_draft.task_submission
    assert not code_row.manually_graded
    assert short_row.grade == 25
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()
    attempt.reconciled.assert_awaited_once_with(mock_request, regular_user.id, course, db)


@pytest.mark.parametrize("resubmit", [False, True])
async def test_teacher_finalization_returns_conflict_when_retry_wins(
    attempt, judge, db, engine, assignment, regular_user, mock_request, monkeypatch, resubmit,
):
    await attempt.save(answer_payload(attempt.task.contents))
    await attempt.submit()
    assignment.auto_grading = False
    await db.commit()
    monkeypatch.setattr(assignments, "revoke_user_certificate", AsyncMock())
    monkeypatch.setattr(assignments, "sync_trailrun_status", AsyncMock())
    original = assignments._apply_grade_and_finalize

    async def retry_before_grading(**kwargs):
        # The initial status check passed. Reopen the attempt before the lock.
        async with AsyncSession(engine, expire_on_commit=False) as other:
            await assignments.retry_assignment_submission(
                mock_request, assignment.assignment_uuid, regular_user, other,
            )
            if resubmit:
                await assignments.handle_assignment_task_submission(
                    mock_request, attempt.task.assignment_task_uuid,
                    AssignmentTaskSubmissionUpdate(task_submission=answer_payload(attempt.task.contents)),
                    regular_user, other,
                )
                newer = await assignments.create_assignment_submission(
                    mock_request, assignment.assignment_uuid, regular_user, other,
                )
                assert newer.submission_status == AssignmentUserSubmissionStatus.SUBMITTED
                # The new submission triggers its own course completion check.
                assignments.check_course_completion_and_create_certificate.reset_mock()
        return await original(**kwargs)

    monkeypatch.setattr(assignments, "_apply_grade_and_finalize", retry_before_grading)
    assignments.check_course_completion_and_create_certificate.reset_mock()
    with pytest.raises(HTTPException) as conflict:
        await attempt.finalize()
    assert conflict.value.status_code == 409
    assignments.check_course_completion_and_create_certificate.assert_not_awaited()


async def test_grading_stops_if_another_session_reopens_the_attempt(
    attempt, judge, db, engine, assignment, course, regular_user, mock_request, monkeypatch,
):
    await attempt.save(answer_payload(attempt.task.contents))
    handed_in = await attempt.submit()
    graded = await db.get(AssignmentUserSubmission, handed_in.id)
    assert graded.submission_status == AssignmentUserSubmissionStatus.GRADED
    await db.commit()
    monkeypatch.setattr(assignments, "revoke_user_certificate", AsyncMock())
    monkeypatch.setattr(assignments, "sync_trailrun_status", AsyncMock())

    async with AsyncSession(engine, expire_on_commit=False) as retry_session:
        await assignments.retry_assignment_submission(
            mock_request, assignment.assignment_uuid, regular_user, retry_session,
        )
    assert graded.submission_status == AssignmentUserSubmissionStatus.GRADED
    judge.submit.reset_mock()
    attempt.audit.reset_mock()

    assert await assignments._apply_grade_and_finalize(
        assignment, course, regular_user.id, graded, db, auto_graded=True,
    ) == {"finalized": False, "reason": "attempt_not_handed_in"}
    assert graded.submission_status == AssignmentUserSubmissionStatus.PENDING
    assert graded.grade == 0
    assert graded.grade_snapshot is None
    judge.submit.assert_not_awaited()
    attempt.audit.assert_not_awaited()


async def test_legacy_full_code_attempt_awaits_review_after_switch_to_code_blanks(
    attempt, db, assignment,
):
    assignment.auto_grading = False
    await db.commit()
    await attempt.edit(contents={"language_id": 174, "test_cases": []})
    await attempt.save({"source_code": "console.log(42)", "language_id": 174})
    handed_in = await attempt.submit()
    assert handed_in.submission_status == AssignmentUserSubmissionStatus.SUBMITTED

    await attempt.edit(contents=definition())

    assert await attempt.grade() == {"finalized": False, "reason": "instructor_review"}


@pytest.mark.parametrize(("text_format", "text", "detail"), [
    ("html", "<p>Question</p>", "Unknown assignment text format"),
    ("markdown", 42, "Invalid Markdown question text"),
    ("markdown", "x" * (ASSIGNMENT_MARKDOWN_LIMIT + 1), "Invalid assignment Markdown content"),
], ids=["unknown-format", "non-text-markdown", "oversize-markdown"])
async def test_task_update_rejects_invalid_question_markdown(attempt, text_format, text, detail):
    with pytest.raises(HTTPException) as error:
        await attempt.edit(
            assignment_type=AssignmentTaskTypeEnum.QUIZ,
            contents={"questions": [{"questionTextFormat": text_format, "questionText": text}]},
        )

    assert error.value.status_code == 422
    assert error.value.detail == detail
    assert await attempt.read(attempt.instructor) == attempt.task.contents
