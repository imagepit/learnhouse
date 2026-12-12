import base64
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from src.db.courses.assignments import (
    AssignmentTaskCreate,
    AssignmentTaskSubmissionUpdate,
    AssignmentTaskTypeEnum,
    AssignmentTaskUpdate,
    AssignmentUserSubmissionStatus,
)
from src.db.trails import Trail
from src.routers import code_execution
from src.services.courses.activities import assignments, code_blanks
from src.services.courses.certifications import are_course_assignments_passed
from src.services.courses.course_gradebook import read_course_gradebook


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
    monkeypatch.setattr(code_execution, "_get_judge0_config", lambda: "dedicated")
    monkeypatch.setattr(code_execution, "_verify_typescript_language", verify)
    monkeypatch.setattr(code_execution, "_submit_queued", submit)
    return SimpleNamespace(submit=submit, verify=verify)


async def test_grading_ignores_client_code_language_snapshot_and_practice(judge):
    contents = code_blanks.validate_definition(definition(), 100)
    task = SimpleNamespace(contents=contents, max_grade_value=100)
    submission = SimpleNamespace(task_submission={
        **answer_payload(contents, expression="typeof value === 'string' ? value.toUpperCase() : Number(value) * 2"),
        "source_code": "fake source",
        "language_id": 71,
        "snapshot": {"template": "fake source"},
        "results": [{"passed": False}],
    })
    assert await assignments._grade_code_task_async(task, submission) == 100
    judge.verify.assert_awaited_once_with("dedicated", 174)
    sent = [call.args for call in judge.submit.await_args_list]
    assert {item[3] for item in sent} == {'"hello"', "21"}
    assert all(item[1] == 174 and "const value: unknown" in item[2] and "fake source" not in item[2] for item in sent)


@pytest.mark.parametrize("value", ["", "UNKNOWN"])
async def test_unanswered_or_case_mismatched_exact_blanks_score_zero(judge, value):
    contents = code_blanks.validate_definition(definition(), 100)
    task = SimpleNamespace(contents=contents, max_grade_value=100)
    submission = SimpleNamespace(task_submission=answer_payload(contents, type_=value))
    assert await assignments._grade_code_task_async(task, submission) == 0
    judge.verify.assert_not_awaited()
    judge.submit.assert_not_awaited()


@pytest.mark.parametrize("failure", ["unsupported", "offline", "timeout", "missing_status", "internal", "unknown"])
async def test_unavailable_judge_leaves_grade_undetermined(judge, failure):
    contents = code_blanks.validate_definition(definition(), 100)
    task = SimpleNamespace(contents=contents, max_grade_value=100)
    submission = SimpleNamespace(task_submission=answer_payload(contents))
    if failure == "unsupported":
        judge.verify.side_effect = ValueError("Unsupported language")
    elif failure == "offline":
        judge.verify.side_effect = HTTPException(503, "Unavailable")
    elif failure == "timeout":
        judge.submit.side_effect = TimeoutError
    else:
        judge.submit.side_effect = None
        statuses = {"missing_status": {}, "internal": {"id": 13}, "unknown": {"id": 25}}
        judge.submit.return_value = {"status": statuses[failure]}
    assert await assignments._grade_code_task_async(task, submission) is None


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


def assert_redacted(contents):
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
    judge.submit.assert_not_awaited()


async def test_zero_point_code_blanks_do_not_block_certification(attempt, judge, db, course, regular_user):
    edited = await attempt.edit(max_grade_value=0)
    await attempt.save(answer_payload(edited.contents))
    assert (await attempt.submit()).submission_status == AssignmentUserSubmissionStatus.GRADED
    assert await are_course_assignments_passed(regular_user.id, course.id, db)
    judge.submit.assert_not_awaited()


@pytest.fixture
def grading_server(monkeypatch):
    client = httpx.AsyncClient
    config = SimpleNamespace(api_url="https://judge.invalid/", client_id=None, client_secret=None)

    def configure(handler):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
        return config

    return configure


@pytest.mark.parametrize("metadata", [
    {"id": 174, "name": "JavaScript"},
    {"id": 74, "name": "TypeScript"},
    {"id": 174, "name": "TypeScript", "is_archived": True},
])
async def test_grading_rejects_unavailable_typescript_language(grading_server, metadata):
    config = grading_server(lambda request: httpx.Response(200, json=metadata))
    with pytest.raises(ValueError, match="TypeScript"):
        await code_execution._verify_typescript_language(config, 174)


async def test_grading_queue_uses_configured_language_and_decodes_result(grading_server):
    token = "00000000-0000-4000-8000-000000000045"
    statuses = iter([1, 2, 3])
    source = "console.log('確認')"
    stdin = "入力"
    output = "確認\n"

    def handle(request):
        if request.url.path == "/languages/174":
            return httpx.Response(200, json={"id": 174, "name": "TypeScript (5.9.3)"})
        assert request.url.params["base64_encoded"] == "true"
        if request.method == "POST":
            assert request.url.path == "/submissions"
            assert request.url.params["wait"] == "false"
            assert json.loads(request.content) == {
                "language_id": 174,
                "source_code": base64.b64encode(source.encode()).decode(),
                "stdin": base64.b64encode(stdin.encode()).decode(),
            }
            return httpx.Response(201, json={"token": token})
        assert request.url.path == f"/submissions/{token}"
        assert request.url.params["fields"] == "status,stdout"
        status = next(statuses)
        stdout = base64.b64encode(output.encode()).decode() if status == 3 else None
        return httpx.Response(200, json={"status": {"id": status}, "stdout": stdout})

    config = grading_server(handle)
    await code_execution._verify_typescript_language(config, 174)
    result = await code_execution._submit_queued(config, 174, source, stdin)
    assert result == {"status": {"id": 3}, "stdout": output}


async def test_grading_queue_stops_before_polling_an_invalid_token(grading_server):
    def handle(request):
        assert request.method == "POST"
        return httpx.Response(201, json={"token": "invalid"})

    with pytest.raises(ValueError, match="invalid submission token"):
        await code_execution._submit_queued(grading_server(handle), 174, "console.log(42)", "")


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
    contents = code_blanks.validate_definition(definition(), 100)
    task = SimpleNamespace(contents=contents, max_grade_value=100)
    submission = SimpleNamespace(task_submission={**answer_payload(contents), "version": "old"})
    assert await assignments._grade_code_task_async(task, submission) is None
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
