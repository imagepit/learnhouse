"""Assignment content gates: the course assignment list applies the activity
reader gate, create_assignment derives chapter_id from the activity, and the
model-answer file under /content follows the assignment's reveal rule.
"""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.activities import Activity, ActivitySubTypeEnum, ActivityTypeEnum
from src.db.courses.assignments import (
    Assignment,
    AssignmentCreate,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
    GradingTypeEnum,
    SolutionRevealEnum,
)
from src.db.users import PublicUser
from src.routers import content_files, local_content
from src.routers.courses.assignments import router as assignments_router
from src.security.auth import get_current_user
from src.services.courses.activities.assignments import (
    create_assignment,
    get_assignments_from_course,
)


def _now():
    return str(datetime.now())


def _assignment(org, course, chapter, activity, uuid, **kw):
    return Assignment(
        title=uuid, description="", published=True, grading_type=GradingTypeEnum.NUMERIC,
        org_id=org.id, course_id=course.id, chapter_id=chapter.id, activity_id=activity.id,
        assignment_uuid=uuid, creation_date=_now(), update_date=_now(), **kw,
    )


@pytest.mark.asyncio
async def test_course_assignment_list_hides_draft_activities_from_learners(
    db, org, course, chapter, activity, admin_user, regular_user, mock_request
):
    draft = Activity(
        id=2, name="Draft", activity_type=ActivityTypeEnum.TYPE_ASSIGNMENT,
        activity_sub_type=ActivitySubTypeEnum.SUBTYPE_ASSIGNMENT_ANY, content={},
        published=False, org_id=org.id, course_id=course.id, activity_uuid="activity_draft",
        creation_date=_now(), update_date=_now(),
    )
    db.add(draft)
    await db.commit()
    live = _assignment(
        org, course, chapter, activity, "assignment_live",
        solution="## 解説", solution_format="markdown", solution_reveal=SolutionRevealEnum.AFTER_GRADING,
    )
    db.add(live)
    db.add(_assignment(org, course, chapter, draft, "assignment_next_week"))
    await db.flush()
    db.add(AssignmentUserSubmission(
        user_id=regular_user.id, assignment_id=live.id, grade=0,
        submission_status=AssignmentUserSubmissionStatus.SUBMITTED,
        assignmentusersubmission_uuid="aus_live", creation_date=_now(), update_date=_now(),
    ))
    await db.commit()

    learner = await get_assignments_from_course(mock_request, course.course_uuid, regular_user, db)
    teacher = await get_assignments_from_course(mock_request, course.course_uuid, admin_user, db)

    assert [a.assignment_uuid for a in learner] == ["assignment_live"]
    assert {a.assignment_uuid for a in teacher} == {"assignment_live", "assignment_next_week"}
    [learner_assignment] = learner
    assert learner_assignment.solution is None
    assert learner_assignment.solution_format is None
    assert learner_assignment.submission_counts is None
    teacher_assignment = next(a for a in teacher if a.assignment_uuid == "assignment_live")
    assert teacher_assignment.solution == "## 解説"
    assert teacher_assignment.solution_format == "markdown"
    assert teacher_assignment.submission_counts == {
        "total": 1, "to_grade": 1, "graded": 0, "late": 0, "pending": 0, "not_submitted": 0,
    }


@pytest.mark.asyncio
async def test_create_assignment_takes_chapter_from_activity(
    db, org, course, chapter, activity, admin_user, mock_request
):
    body = AssignmentCreate(
        title="t", description="", grading_type=GradingTypeEnum.NUMERIC,
        org_id=org.id, course_id=course.id, chapter_id=9999, activity_id=activity.id,
    )
    with patch(
        "src.services.courses.activities.assignments.check_limits_with_usage", new_callable=AsyncMock
    ), patch(
        "src.services.courses.activities.assignments.increase_feature_usage", new_callable=AsyncMock
    ):
        created = await create_assignment(mock_request, body, admin_user, db)

    row = await db.get(Assignment, created.id)
    assert row.chapter_id == chapter.id


SOLUTION_PATH = (
    "orgs/org_test/courses/course_test/activities/activity_test/"
    "assignments/assignment_corrige/solution/solution_abc.pdf"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("router", [content_files, local_content])
async def test_solution_file_follows_reveal_rule(
    router, db, org, course, chapter, activity, admin_user, regular_user, mock_request
):
    assignment = _assignment(
        org, course, chapter, activity, "assignment_corrige",
        solution_file="solution_abc.pdf", solution_reveal=SolutionRevealEnum.ON_SUBMISSION,
    )
    db.add(assignment)
    await db.commit()
    await db.refresh(assignment)

    # No submission yet: the learner can open the activity but not the corrige
    with pytest.raises(HTTPException) as exc:
        await router._check_content_access(SOLUTION_PATH, regular_user, db, request=mock_request)
    assert exc.value.status_code == 403

    # Instructors always can; it's a gated (not shared-cacheable) file
    assert await router._check_content_access(
        SOLUTION_PATH, admin_user, db, request=mock_request
    ) is False

    db.add(AssignmentUserSubmission(
        user_id=regular_user.id, assignment_id=assignment.id, grade=0,
        submission_status=AssignmentUserSubmissionStatus.SUBMITTED,
        assignmentusersubmission_uuid="aus_corrige", creation_date=_now(), update_date=_now(),
    ))
    await db.commit()
    assert await router._check_content_access(
        SOLUTION_PATH, regular_user, db, request=mock_request
    ) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("router", [content_files, local_content])
@pytest.mark.parametrize("segment", ["/solution/", "/courses/", "/activities/", "/assignments/"])
async def test_solution_gate_ignores_segment_case(
    router, segment, db, org, course, chapter, activity, regular_user, mock_request
):
    # On a case-insensitive disk these name the same file, so they must hit the same gate
    db.add(_assignment(
        org, course, chapter, activity, "assignment_corrige",
        solution_file="solution_abc.pdf", solution_reveal=SolutionRevealEnum.ON_SUBMISSION,
    ))
    await db.commit()

    path = SOLUTION_PATH.replace(segment, segment.upper())
    with pytest.raises(HTTPException) as exc:
        await router._check_content_access(path, regular_user, db, request=mock_request)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("router", [content_files, local_content])
@pytest.mark.parametrize("old,new", [("/solution/", "/ſolution/"), ("/activities/", "/actıvities/")])
async def test_content_path_refuses_non_ascii_directories(router, old, new, db, regular_user, mock_request):
    # Some filesystems fold these onto ASCII letters, so they could name the same file
    with pytest.raises(HTTPException) as exc:
        await router._check_content_access(
            SOLUTION_PATH.replace(old, new), regular_user, db, request=mock_request
        )
    assert exc.value.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("router", [content_files, local_content])
async def test_only_public_by_design_paths_are_shared_cacheable(router, db, org, anonymous_user):
    assert await router._check_content_access("orgs/org_test/logos/logo.png", anonymous_user, db) is True
    assert await router._check_content_access("users/user_x/avatars/a.png", anonymous_user, db) is True
    assert router.content_cache_control(False).startswith("private")


@pytest.mark.asyncio
async def test_solution_file_refuses_anonymous_and_api_tokens(db, anonymous_user):
    from src.db.users import APITokenUser
    from src.security.submission_file_access import enforce_solution_file_access

    parts = SOLUTION_PATH.split("/")
    with pytest.raises(HTTPException) as exc:
        await enforce_solution_file_access(parts, anonymous_user, db)
    assert exc.value.status_code == 401

    # A token never passed the assignments rights check this path relies on.
    token = APITokenUser(id=1, org_id=1, created_by_user_id=1, rights={"assignments": {"action_read": True}})
    with pytest.raises(HTTPException) as exc:
        await enforce_solution_file_access(parts, token, db)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_solution_file_path_must_match_the_assignment_course(
    db, org, course, chapter, activity, admin_user
):
    from src.security.submission_file_access import enforce_solution_file_access

    db.add(_assignment(
        org, course, chapter, activity, "assignment_corrige", solution_file="solution_abc.pdf",
    ))
    await db.commit()

    # Unknown assignment
    with pytest.raises(HTTPException) as exc:
        await enforce_solution_file_access(
            SOLUTION_PATH.replace("assignment_corrige", "assignment_missing").split("/"), admin_user, db
        )
    assert exc.value.status_code == 404

    # Real assignment, but the path names another course
    with pytest.raises(HTTPException) as exc:
        await enforce_solution_file_access(
            SOLUTION_PATH.replace("course_test", "course_other").split("/"), admin_user, db
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_course_assignment_list_skips_assignments_without_an_activity(
    db, org, course, chapter, activity, regular_user, mock_request
):
    db.add(_assignment(org, course, chapter, activity, "assignment_live"))
    stray = _assignment(org, course, chapter, activity, "assignment_stray")
    stray.activity_id = 999
    db.add(stray)
    await db.commit()

    learner = await get_assignments_from_course(mock_request, course.course_uuid, regular_user, db)
    assert [a.assignment_uuid for a in learner] == ["assignment_live"]


def test_locked_assignment_excludes_markdown_format():
    from src.db.courses.assignments import AssignmentRead, GradingTypeEnum
    from src.services.courses.activities.assignments import _apply_solution_visibility

    assignment = Assignment(
        title="Quiz", description="Question", description_format="markdown",
        grading_type=GradingTypeEnum.PERCENTAGE,
        solution=":::note Secret", solution_format="markdown", assignment_uuid="assignment_rich",
        id=1, org_id=1, course_id=1, chapter_id=1, activity_id=1,
    )
    for unlocked in (False, True):
        result = _apply_solution_visibility(
            AssignmentRead.model_validate(assignment), assignment, unlocked=unlocked
        )
        assert result.description_format == "markdown"
        assert result.solution_format == ("markdown" if unlocked else None)
        assert result.solution == (":::note Secret" if unlocked else None)


@pytest.fixture
async def assignment_api(engine, admin_user):
    app = FastAPI()
    app.include_router(assignments_router, prefix="/assignments")
    instructor = PublicUser.model_validate(admin_user)

    async def request_db():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session

    app.dependency_overrides[get_current_user] = lambda: instructor
    app.dependency_overrides[get_db_session] = request_db
    with patch(
        "src.services.courses.activities.assignments.check_limits_with_usage", new_callable=AsyncMock
    ), patch(
        "src.services.courses.activities.assignments.increase_feature_usage", new_callable=AsyncMock
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["description", "solution"])
async def test_assignment_api_accepts_100000_markdown_characters_and_rejects_more(
    assignment_api, org, course, chapter, activity, field,
):
    markdown = "文" * 100_000
    body = {
        "title": "Markdown boundary", "description": "", "grading_type": "NUMERIC",
        "org_id": org.id, "course_id": course.id, "chapter_id": chapter.id, "activity_id": activity.id,
        field: markdown, f"{field}_format": "markdown",
    }
    rejected_create = await assignment_api.post("/assignments/", json={**body, field: markdown + "超"})
    assert rejected_create.status_code == 422

    created = await assignment_api.post("/assignments/", json=body)
    assert created.status_code == 200, created.text
    path = f"/assignments/{created.json()['assignment_uuid']}"
    rejected_update = await assignment_api.put(path, json={field: markdown + "超"})
    assert rejected_update.status_code == 422

    saved = await assignment_api.get(path)
    assert saved.status_code == 200, saved.text
    assert saved.json()[field] == markdown
    assert saved.json()[f"{field}_format"] == "markdown"


@pytest.mark.asyncio
async def test_assignment_api_reads_legacy_text_as_plain_when_format_is_unspecified(
    assignment_api, db, org, course, chapter, activity,
):
    legacy = _assignment(org, course, chapter, activity, "assignment_legacy", solution="**文字どおり**")
    legacy.description = "# 文字どおり\n" + "文" * 100_000
    db.add(legacy)
    await db.commit()
    path = f"/assignments/{legacy.assignment_uuid}"

    updated = await assignment_api.put(path, json={"title": "Edited legacy assignment"})
    assert updated.status_code == 200, updated.text
    saved = await assignment_api.get(path)
    assert saved.status_code == 200, saved.text
    assert saved.json()["description"] == legacy.description
    assert saved.json()["description_format"] == "plain"
    assert saved.json()["solution"] == legacy.solution
    assert saved.json()["solution_format"] == "plain"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("invalid_question", "detail"),
    [
        pytest.param(
            {"questionTextFormat": "html", "questionText": "Question"},
            "Unknown assignment text format", id="unknown-format",
        ),
        pytest.param(
            {"questionTextFormat": "markdown", "questionText": {"type": "doc"}},
            "Invalid Markdown question text", id="markdown-object",
        ),
        pytest.param(
            {"questionTextFormat": "markdown"},
            "Invalid Markdown question text", id="markdown-missing-text",
        ),
    ],
)
async def test_quiz_task_api_validates_question_formats_on_create_and_update(
    assignment_api, db, org, course, chapter, activity, invalid_question, detail,
):
    assignment = _assignment(org, course, chapter, activity, "assignment_quiz")
    db.add(assignment)
    await db.commit()
    tasks_path = f"/assignments/{assignment.assignment_uuid}/tasks"
    valid_contents = {"questions": [
        {"questionTextFormat": "markdown", "questionText": "## 設問"},
        {"questionText": "**従来の設問**"},
    ]}
    invalid_contents = {"questions": [invalid_question]}
    body = {"title": "Quiz", "description": "", "hint": "", "assignment_type": "QUIZ"}

    rejected_create = await assignment_api.post(tasks_path, json={**body, "contents": invalid_contents})
    assert rejected_create.status_code == 422
    assert rejected_create.json()["detail"] == detail

    created = await assignment_api.post(tasks_path, json={**body, "contents": valid_contents})
    assert created.status_code == 200, created.text
    task_uuid = created.json()["assignment_task_uuid"]

    rejected_update = await assignment_api.put(f"{tasks_path}/{task_uuid}", json={"contents": invalid_contents})
    assert rejected_update.status_code == 422
    assert rejected_update.json()["detail"] == detail

    saved = await assignment_api.get(tasks_path)
    assert saved.status_code == 200, saved.text
    [task] = saved.json()
    assert task["assignment_task_uuid"] == task_uuid
    assert task["contents"] == valid_contents
