from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlmodel import select
from starlette.requests import Request

from src.db.courses.activities import Activity
from src.db.courses.assignments import (
    Assignment, AssignmentTask, AssignmentTaskTypeEnum, AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
)
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.trail_runs import TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.db.users import APITokenUser
from src.services.courses.activities import assignments, outline_quizzes
from src.services.courses.activities.activities import keep_server_owned_metadata
from src.services.courses.certifications import are_course_assignments_passed, is_course_fully_completed


TOKEN_ID = "apitoken_test_outline_quizzes"


@pytest.fixture
async def import_context(db, course, org, mock_request, monkeypatch):
    course.extra_metadata = {"outline": {"courseId": "training", "editionId": "v1"}}
    await db.commit()
    monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMPORT_TOKEN_UUID", TOKEN_ID)
    monkeypatch.setattr(outline_quizzes, "check_limits_with_usage", AsyncMock())
    monkeypatch.setattr(outline_quizzes, "increase_feature_usage", AsyncMock())
    monkeypatch.setattr(outline_quizzes, "track_activity_created", AsyncMock())
    request = Request({**mock_request.scope, "headers": [(b"x-learnhouse-outline-import", b"1")]})
    principal = APITokenUser(
        org_id=org.id,
        user_uuid=TOKEN_ID,
        rights={"courses": {"action_update": True}, "assignments": {"action_create": True}},
    )
    return request, principal


def quiz_input():
    return outline_quizzes.OutlineQuizImport.model_validate({
        "course_id": "training",
        "edition_id": "v1",
        "quizzes": [{
            "document_id": str(uuid4()),
            "revision": 3,
            "title": "Git",
            "solution": "### 問題1\n\n解説",
            "questions": [{
                "prompt": "Which command?",
                "response_type": "single",
                "options": [{"text": "1. git init", "correct": True}, {"text": "2. git push", "correct": False}],
            }],
        }],
    })


async def run_import(db, course, import_context, source):
    request, principal = import_context
    return await outline_quizzes.import_outline_quizzes(request, course.course_uuid, source, principal, db)


def add_submission(db, assignment, user):
    submission = AssignmentUserSubmission(
        user_id=user.id,
        assignment_id=assignment.id,
        assignmentusersubmission_uuid=f"assignmentusersubmission_{uuid4()}",
        submission_status=AssignmentUserSubmissionStatus.GRADED,
        grade=100,
        creation_date="",
        update_date="",
    )
    db.add(submission)
    return submission


@pytest.mark.asyncio
async def test_import_preserves_existing_activity_and_attempts(db, course, activity, regular_user, import_context):
    source = quiz_input()
    owner = {"user_id": regular_user.id, "org_id": course.org_id}
    trail = Trail(**owner)
    db.add(trail)
    await db.flush()
    run = TrailRun(trail_id=trail.id, course_id=course.id, creation_date="", update_date="", **owner)
    db.add(run)
    await db.flush()
    db.add(TrailStep(
        trailrun_id=run.id, trail_id=trail.id, activity_id=activity.id, course_id=course.id,
        complete=True, teacher_verified=False, grade="", creation_date="", update_date="", **owner,
    ))
    await db.commit()
    assert await is_course_fully_completed(regular_user.id, course.id, db)
    assert await are_course_assignments_passed(regular_user.id, course.id, db)
    [created] = await run_import(db, course, import_context, source)
    assert created.created
    assert not await is_course_fully_completed(regular_user.id, course.id, db)

    chapter_links = (await db.execute(select(CourseChapter).order_by(CourseChapter.order))).scalars().all()
    assert [link.order for link in chapter_links] == [1, 2]
    assert (await db.get(Chapter, chapter_links[-1].chapter_id)).name == "確認クイズ"
    original_link = (await db.execute(select(ChapterActivity).where(ChapterActivity.activity_id == activity.id))).scalar_one()
    assert original_link.chapter_id == chapter_links[0].chapter_id
    assert activity.content == {"type": "doc", "content": []}
    assert activity.current_version == 1

    [assignment] = (await db.execute(select(Assignment))).scalars().all()
    [task] = (await db.execute(select(AssignmentTask))).scalars().all()
    assert assignment.assignment_uuid == created.assignment_uuid
    assert task.assignment_task_uuid == created.task_uuid
    assert assignment.published and assignment.auto_grading and assignment.show_correct_answers
    assert assignment.allow_retries and assignment.max_retries == 0
    assert assignment.solution == "### 問題1\n\n解説"
    assert assignment.solution_format == "markdown"
    assert task.assignment_type == AssignmentTaskTypeEnum.QUIZ
    option = task.contents["questions"][0]["options"][0]
    assert option["assigned_right_answer"]
    assert not await are_course_assignments_passed(regular_user.id, course.id, db)
    submission = add_submission(db, assignment, regular_user)
    await db.commit()
    assert await are_course_assignments_passed(regular_user.id, course.id, db)

    source.quizzes[0].revision += 1
    source.quizzes[0].questions[0].prompt = "Changed in Outline"
    [existing] = await run_import(db, course, import_context, source)
    assert not existing.created and existing.revision == created.revision
    assert existing.activity_uuid == created.activity_uuid
    assert existing.assignment_uuid == created.assignment_uuid
    assert existing.task_uuid == created.task_uuid
    assert len((await db.execute(select(Chapter))).scalars().all()) == 2
    assert len((await db.execute(select(Activity))).scalars().all()) == 2
    assert len((await db.execute(select(Assignment))).scalars().all()) == 1
    [same_task] = (await db.execute(select(AssignmentTask))).scalars().all()
    assert same_task.contents["questions"][0]["questionText"] == "Which command?"
    assert same_task.contents["questions"][0]["options"][0]["optionUUID"] == option["optionUUID"]
    assert await db.get(AssignmentUserSubmission, submission.id) == submission


@pytest.mark.asyncio
async def test_feedback_belongs_to_the_graded_attempt(db, course, regular_user, admin_user, import_context):
    await run_import(db, course, import_context, quiz_input())
    [assignment] = (await db.execute(select(Assignment))).scalars().all()
    activity = await db.get(Activity, assignment.activity_id)
    binding = activity.extra_metadata
    assert keep_server_owned_metadata(binding, None, outline_import=True) == {}
    assert keep_server_owned_metadata({}, binding) == binding
    assert keep_server_owned_metadata({"outlineQuiz": {"documentId": "fake"}}, binding) == binding

    async def visible(user):
        return (
            await assignments._student_may_see_answer_key(user, assignment, db),
            await assignments._student_may_see_solution(user, assignment, db),
        )

    assert await visible(regular_user) == (False, False)
    submission = add_submission(db, assignment, regular_user)
    await db.flush()
    assert await visible(regular_user) == (True, True)
    assert await visible(admin_user) == (False, False)
    activity.extra_metadata = None
    await db.flush()
    assert await visible(regular_user) == (False, False)
    activity.extra_metadata = binding
    submission.submission_status = AssignmentUserSubmissionStatus.PENDING
    await db.flush()
    assert await visible(regular_user) == (False, False)
    submission.submission_status = AssignmentUserSubmissionStatus.GRADED
    await db.flush()
    assert await visible(regular_user) == (True, True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["no_header", "another_token", "no_assignment_right", "another_org", "session_user", "another_binding"]
)
async def test_import_rejects_invalid_target_or_token(db, course, import_context, mock_request, admin_user, case):
    request, principal = import_context
    source = quiz_input()
    if case == "no_header":
        request = mock_request
    elif case == "another_token":
        principal.user_uuid = "apitoken_other"
    elif case == "no_assignment_right":
        principal.rights.pop("assignments")
    elif case == "another_org":
        principal.org_id += 1
    elif case == "session_user":
        principal = admin_user
    else:
        source.edition_id = "wrong"

    with pytest.raises(HTTPException) as err:
        await run_import(db, course, (request, principal), source)
    assert err.value.status_code == (409 if case == "another_binding" else 403)
    assert not (await db.execute(select(Chapter))).scalars().all()


@pytest.mark.asyncio
async def test_failure_rolls_back_every_quiz_in_the_request(db, course, import_context, monkeypatch):
    source = quiz_input()
    other = quiz_input().quizzes[0]
    source.quizzes.append(other)
    other.title = "Unexpected stored content"
    original_refresh = db.refresh

    async def refresh_with_invalid_readback(row):
        await original_refresh(row)
        if isinstance(row, Assignment) and row.title == other.title:
            row.solution = "different stored solution"

    monkeypatch.setattr(db, "refresh", refresh_with_invalid_readback)
    with pytest.raises(HTTPException, match="Saved Outline quiz did not match"):
        await run_import(db, course, import_context, source)
    await db.rollback()
    for model in (Chapter, CourseChapter, Activity, ChapterActivity, Assignment, AssignmentTask):
        assert not (await db.execute(select(model))).scalars().all()

@pytest.mark.asyncio
async def test_import_route_rejects_invalid_input_before_saving(db, course, import_context):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from src.core.events.database import get_db_session
    from src.routers.courses.activities.activities import router
    from src.security.auth import get_current_user

    _, principal = import_context
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: principal
    payload = quiz_input().model_dump(mode="json")
    path = f"/outline-quizzes/{course.course_uuid}"
    headers = {"X-LearnHouse-Outline-Import": "1"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        options = payload["quizzes"][0]["questions"][0]["options"]
        options[0]["correct"] = False
        rejected_answer = await client.post(path, json=payload, headers=headers)
        assert rejected_answer.status_code == 422
        assert "Correct options" in rejected_answer.text

        options[0]["correct"] = True
        payload["quizzes"].append(payload["quizzes"][0])
        rejected_document = await client.post(path, json=payload, headers=headers)
        assert rejected_document.status_code == 422
        assert "must appear once" in rejected_document.text
        assert not (await db.execute(select(Activity))).scalars().all()

        payload["quizzes"].pop()
        result = await client.post(path, json=payload, headers=headers)
        assert result.status_code == 200
        assert result.json()[0]["created"] is True


@pytest.mark.asyncio
async def test_import_returns_404_if_course_disappears_after_authorization(db, course, import_context, monkeypatch):
    monkeypatch.setattr(outline_quizzes, "check_resource_access", AsyncMock())
    monkeypatch.setattr(outline_quizzes, "authorize_assignment_access", AsyncMock())
    course.course_uuid = "course_removed"
    request, principal = import_context
    with pytest.raises(HTTPException, match="Course not found") as error:
        await outline_quizzes.import_outline_quizzes(request, "course_test", quiz_input(), principal, db)
    assert error.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["duplicate_chapter", "missing_chapter_binding"])
async def test_import_rejects_ambiguous_existing_bindings(db, course, activity, import_context, case):
    source = quiz_input()
    await run_import(db, course, import_context, source)
    chapters = (await db.execute(select(Chapter).order_by(Chapter.id))).scalars().all()
    if case == "duplicate_chapter":
        chapters[0].extra_metadata = chapters[1].extra_metadata
    else:
        chapters[1].extra_metadata = {}
    await db.commit()

    with pytest.raises(HTTPException) as error:
        await run_import(db, course, import_context, source)
    assert error.value.status_code == 409
    assert len((await db.execute(select(Assignment))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_import_appends_only_previously_unseen_documents(db, course, import_context):
    source = quiz_input()
    [created] = await run_import(db, course, import_context, source)
    source.quizzes.append(quiz_input().quizzes[0])
    [existing, added] = await run_import(db, course, import_context, source)
    assert not existing.created and existing.activity_uuid == created.activity_uuid
    assert added.created and added.activity_uuid != created.activity_uuid
    assert len((await db.execute(select(Chapter))).scalars().all()) == 1
