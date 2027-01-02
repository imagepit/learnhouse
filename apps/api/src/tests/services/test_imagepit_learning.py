"""学習運営サービスの契約を、実際のルーターとDBで確かめる。"""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import event
from sqlmodel import delete
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.activities import Activity, ActivityTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CourseCompletionRule
from src.db.paths import Path as LearningPath, PathCourse, PathEnrollment
from src.db.trail_runs import TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.db.user_audit_events import UserAuditEvent, UserAuditEventType as Event
from src.db.usergroup_extras import UserGroupManager, UserGroupSchedule
from src.db.usergroup_resources import UserGroupResource
from src.db.usergroup_user import UserGroupUser
from src.db.users import AnonymousUser, APITokenUser, PublicUser, User
from src.router import v1_router
from src.security.auth import get_current_user
from src.services.imagepit_learning import models as m
from src.tests.services.test_usergroups_v2_core import mkgroup, mkuser

BASE = "/api/v1/imagepit/learning/"
MATERIALS = dict(org_id=1, course_uuids=["course_test"], chapter_uuids=["chapter_test"], activity_uuids=["activity_test"])
BOOK = "courses/course_test/gradebook"
STATUS = "learners/2/paths/path_test?org_id=1"
EVENTS = "learners/2/activity"
ROUTES = [
    ("session?org_slug=test-org", None, m.Session),
    ("members?org_id=1", None, m.Members),
    ("learners/2?org_id=1", None, m.Learner),
    ("paths?org_id=1", None, list[m.Path]),
    ("materials", MATERIALS, m.Materials),
    ("paths/path_test?org_id=1", None, m.Outline),
    ("learners/2/paths?org_id=1", None, list[m.Enrollment]),
    (STATUS, None, m.PathStatus),
    (EVENTS, {"org_id": 1}, m.ActivityLog),
    ("lessons/activity_test", None, m.Reader),
    (BOOK, None, m.Gradebook),
]


def test_contract_examples():
    doc = Path(__file__).resolve().parents[5] / "docs/imagepit/learning-api.md"
    examples = re.findall(r"```json\n(.*?)\n```", doc.read_text(), re.S)
    for (_, _, model), example in zip(ROUTES, examples, strict=True):
        obj = TypeAdapter(model).validate_json(example)
        assert TypeAdapter(model).dump_python(obj, mode="json") == json.loads(example)
    with pytest.raises(ValidationError):
        m.Person.model_validate(dict(id=2, username="u", first_name="", last_name="", email="private"))
    app = FastAPI()
    app.include_router(v1_router)
    assert not any(name.startswith(BASE) for name in app.openapi()["paths"])


@pytest.fixture
def keys(tmp_path, monkeypatch):
    path = tmp_path / "keys"
    monkeypatch.setenv("LEARNHOUSE_LEARNING_OPS_KEY_FILE", str(path))
    path.write_text("old\n\ncurrent\n")
    return path


@pytest.fixture
async def call(db, engine, keys, activity, other_org, admin_user, regular_user):
    users = {"self": regular_user, "admin": admin_user, "anon": AnonymousUser(), "token": APITokenUser(id=1, org_id=1)}
    for uid, who in enumerate(("manager", "parent", "peer", "outside"), 3):
        row = await mkuser(db, uid, f"{who}@example.org", org_id=2 if who == "outside" else 1)
        users[who] = PublicUser.model_validate(row)
    await mkgroup(db, 9, "親")
    await mkgroup(db, 10, "会社 / 1月", parent_id=9)
    await mkgroup(db, 11, "他部署")
    db.add_all([
        UserGroupManager(usergroup_id=10, user_id=3, org_id=1, can_manage_members=False),
        UserGroupManager(usergroup_id=9, user_id=4, org_id=1),
        UserGroupUser(usergroup_id=10, user_id=2, org_id=1, sources=["inherited"]),
        UserGroupUser(usergroup_id=11, user_id=2, org_id=1),
        UserGroupResource(usergroup_id=10, resource_uuid="course_test", org_id=1),
        LearningPath(id=1, org_id=1, path_uuid="path_test", name="研修", published=True),
        PathCourse(path_id=1, course_id=1),
        PathEnrollment(path_id=1, user_id=2),
        Trail(id=1, org_id=1, user_id=2, trail_uuid="trail_test"),
        TrailRun(id=1, trail_id=1, course_id=1, org_id=1, user_id=2, creation_date="", update_date=""),
    ])
    await db.commit()

    async def session():
        async with AsyncSession(engine, expire_on_commit=False) as request_session:
            yield request_session

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def request(url, who="self", body=None, key="current"):
            app.dependency_overrides[get_current_user] = lambda: users[who]
            headers = {"X-Learning-Ops-Key": key} if key is not None else {}
            return await client.request("GET" if body is None else "POST", BASE + url, json=body, headers=headers)

        yield request


@pytest.mark.parametrize("url,body,model", ROUTES)
async def test_permissions(call, url, body, model):
    for who in ("self", "manager", "parent", "admin", "peer", "outside", "anon", "token"):
        expected = 200
        if not url.startswith("members?"):
            if who == "anon":
                expected = 401
            elif who in ("outside", "token") or (url == BOOK and who != "admin"):
                expected = 403
            elif url.startswith("learners/") and who == "peer":
                expected = 403
        response = await call(url, who, body)
        assert response.status_code == expected, (who, response.text)
        assert response.headers["cache-control"] == "private, no-store"
        if expected == 200:
            TypeAdapter(model).validate_json(response.content)
    assert (await call(url, "admin", body, key=None)).status_code == 401


async def test_rotating_keys(call, keys):
    url = "members?org_id=1"
    assert (await call(url, key="old")).status_code == 200
    keys.write_text("current\n")
    assert (await call(url, key="old")).status_code == 401
    assert (await call(url, key="")).status_code == 401
    keys.unlink()
    assert (await call(url)).status_code == 401


async def test_group_boundaries(call, db):
    url = "session?org_slug=test-org"
    assert {g["id"] for g in (await call(url, "parent")).json()["groups"] if g["members"]} == {9, 10}
    assert (await call(url, "manager")).json()["groups"] == [
        dict(id=10, name="会社 / 1月", member=False, progress=True, members=False)
    ]
    assert (await call(url, "peer")).json()["groups"] == []
    assert (await call(url, "admin")).json()["admin"]
    learner = "learners/2?org_id=1"
    assert (await call(learner)).json()["member_groups"] == [10, 11]
    for who in ("manager", "parent"):
        result = (await call(learner, who)).json()
        assert result["groups"] == result["member_groups"] == [10]
    (await db.get(User, 5)).signup_method = "anonymized"
    await db.commit()
    assert (await call("members?org_id=1")).json() == dict(user_ids=[1, 2, 3, 4], group_ids=[9, 10, 11],
                                                           path_uuids=["path_test"])
    for url in ("session?org_slug=missing", "members?org_id=99", "paths/unknown?org_id=1",
                "learners/2/paths/unknown?org_id=1", "lessons/unknown", "courses/course_missing/gradebook", "learners/6?org_id=1"):
        assert (await call(url, "admin")).status_code == 404
    assert (await call("learners/6?org_id=1", "parent")).status_code == 403


async def test_materials_and_visibility(call, db, course, activity):
    assert (await call("learners/2/paths?org_id=1")).json()[0]["group_ids"] == [10]
    assert (await call("lessons/activity_test", "peer")).json()["recordable"] is False
    assert (await call("materials", body=MATERIALS)).json()["chapters"]["chapter_test"]["number"] == 1
    course.published = False
    await db.commit()
    item = (await call("paths/path_test?org_id=1")).json()["courses"][0]
    assert item["restricted"] and item["chapters"][0]["lessons"][0]["sections"] == [{"section_id": "", "title": ""}]
    assert (await call(STATUS)).json()["courses"] == []
    activity.published = False
    db.add(Course(name="別組織", org_id=2, course_uuid="course_other", public=False, open_to_contributors=False, creation_date="", update_date=""))
    await db.execute(delete(CourseChapter))
    await db.commit()
    body = {**MATERIALS, "course_uuids": ["course_test", "course_other", "missing"]}
    result = (await call("materials", body=body)).json()
    assert result["courses"] == {"course_test": "Test Course"}
    assert result["activities"] == {"activity_test": "Test Activity"}
    assert result["chapters"]["chapter_test"] == dict(name="Test Chapter", number=None, lessons=[],
                                                       activity_uuids=["activity_test"])
    for field in ("course_uuids", "chapter_uuids", "activity_uuids"):
        assert (await call("materials", body={**body, field: ["x"] * 1001})).status_code == 422
    response = await call(EVENTS, body=dict(org_id=1, activity_uuids=["x"] * 1001))
    assert response.status_code == 422
    assert response.headers["cache-control"] == "private, no-store"


async def test_log_and_gradebook(call, db, activity, assignment_task, graded_submission):
    activity.activity_type = ActivityTypeEnum.TYPE_ASSIGNMENT
    graded_submission.imagepit_passed = True
    db.add(CourseCompletionRule(course_id=1, required_assignment_uuids=["assignment_test"]))
    start = datetime(2027, 1, 1, tzinfo=timezone.utc)
    for i, kind in enumerate((Event.ASSIGNMENT_SUBMITTED, Event.ASSIGNMENT_GRADED, Event.ASSIGNMENT_GRADED)):
        db.add(UserAuditEvent(user_id=2, org_id=1, event_type=kind, target_uuid="assignment_test",
                              created_at=start + timedelta(hours=i),
                              audit_metadata=dict(course_name="研修", grade=10 if i == 1 else 0, max_grade=100,
                                                  passed=True, attempt_number=1)))
    await db.commit()
    status = (await call(STATUS)).json()["courses"][0]
    lesson = status["chapters"][0]["lessons"][0]
    assert lesson["sections"] == []
    assert (await call("materials", body=MATERIALS)).json()["chapters"]["chapter_test"]["lessons"][0]["sections"] == []
    item = lesson["assignment"]
    assert item == dict(assignment_uuid="assignment_test", kind="exercise", state="passed",
                        attempt_number=1, passed_before=True)
    result = (await call(BOOK, "admin")).json()
    assert result["groups"] == [dict(id=10, name="会社 / 1月", user_ids=[2])]
    assert result["learners"][0]["results"][0]["display_grade"] == "85/100"
    assert result["learners"][0]["completion"] is not None
    body = dict(org_id=1, since="2027-01-01T00:00:00Z", until="2027-01-01T01:00:00Z")
    result = (await call(EVENTS, body=body)).json()
    assert result["submitted"][0]["at"] == body["since"]
    assert [row["passed"] for row in result["graded"]] == [True, False]
    assert result["lessons"]["activity_test"]["order"] == [1, 1, 1, 1]
    assert (await call(EVENTS, body=dict(org_id=1))).json()["lessons"] == {}
    await db.execute(delete(ChapterActivity))
    await db.commit()
    lesson = (await call(EVENTS, body=body)).json()["lessons"]["activity_test"]
    assert lesson["chapter_uuid"] is lesson["chapter_name"] is None


async def test_completion_window(call, db):
    db.add(TrailStep(trailrun_id=1, trail_id=1, activity_id=1, course_id=1, org_id=1, user_id=2,
                     complete=True, teacher_verified=False, grade="", creation_date="2027-01-01 00:00:00", update_date=""))
    await db.commit()
    body = dict(org_id=1, since="2026-12-31T23:00:00Z", until="2027-01-01T00:00:00Z")
    result = (await call(EVENTS, body=body)).json()
    assert result["completed"][0]["completed_at"] == body["until"]
    assert result["lessons"] == {}
    body["activity_uuids"] = ["activity_test"] * 1000
    assert "activity_test" in (await call(EVENTS, body=body)).json()["lessons"]
    assert (await call(BOOK, "admin")).json()["learners"][0]["completed_activities"] == 1


async def test_heading_queries_are_batched(call, db, activity, engine):
    activity.extra_metadata = {"reader_layout": "sections"}
    activity.content = {"type": "doc", "content": [
        {"type": "heading", "attrs": {"level": 2}, "content": [{"text": "本文"}]}
    ]}
    await db.commit()

    async def read():
        statements = []

        def note(connection, cursor, statement, *_):
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", note)
        try:
            result = (await call("paths/path_test?org_id=1")).json()
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", note)
        assert all(c["chapters"][0]["lessons"][0]["sections"][0]["title"] == "本文" for c in result["courses"])
        return len(statements)

    before = await read()
    for i in range(2, 76):
        db.add(Course(id=i, name=str(i), course_uuid=f"course_{i}", org_id=1, published=True, public=True, open_to_contributors=False,
                      creation_date="", update_date=""))
        db.add(PathCourse(path_id=1, course_id=i, position=i))
        db.add(Chapter(id=i, name=str(i), chapter_uuid=f"chapter_{i}", org_id=1, course_id=i))
        db.add(CourseChapter(course_id=i, org_id=1, chapter_id=i, order=1, creation_date="", update_date=""))
        db.add(Activity(id=i, course_id=i, org_id=1, activity_uuid=f"activity_{i}", name=str(i), published=True,
                        activity_type=activity.activity_type, activity_sub_type=activity.activity_sub_type,
                        extra_metadata=activity.extra_metadata, content=activity.content))
        db.add(ChapterActivity(activity_id=i, course_id=i, org_id=1, chapter_id=i, order=1, creation_date="", update_date=""))
    await db.commit()
    assert await read() == before


async def test_editor_without_grading_rights(call, db, user_role):
    user_role.rights = {
        **user_role.rights, "courses": {**user_role.rights["courses"], "action_update": True},
    }
    await db.commit()
    response = await call(BOOK)
    assert response.status_code == 403
    assert response.json()["detail"] == "Grading access required"


async def test_locked_lesson_and_expired_membership(call, db, activity):
    await db.execute(delete(UserGroupResource))
    activity.lock_type = "restricted"
    now = datetime.now(timezone.utc)
    db.add(UserGroupUser(usergroup_id=10, user_id=5, org_id=1, expires_at=now - timedelta(days=1)))
    db.add(UserGroupSchedule(usergroup_id=11, user_id=5, org_id=1, starts_at=now + timedelta(days=1)))
    await db.commit()
    assert (await call("session?org_slug=test-org", "peer")).json()["groups"] == []
    assert (await call("lessons/activity_test")).status_code == 403
    lesson = (await call(STATUS)).json()["courses"][0]["chapters"][0]["lessons"][0]
    assert (await call(STATUS, "admin")).json()["courses"][0]["chapters"][0]["lessons"][0] == lesson
    assert lesson["locked"] and lesson["sections"] == [{"section_id": "", "title": ""}]


async def test_hidden_course_and_empty_chapter(call, db, course, activity):
    course.public = False
    await db.execute(delete(UserGroupResource))
    db.add(UserGroupResource(usergroup_id=9, resource_uuid="course_test", org_id=1))
    await db.commit()
    mine = (await call(STATUS)).json()
    assert mine["courses"][0]["hidden"] and mine["courses"][0]["name"] == course.name
    assert (await call(STATUS, "admin")).json() == mine
    activity.published = False
    await db.commit()
    path = (await call("paths/path_test?org_id=1")).json()
    assert path["courses"][0]["chapters"][0]["lessons"] == []
    assert (await call(BOOK, "admin")).json()["total_activities"] == 1


async def test_unavailable_and_grade_display(call, db, activity, assignment, assignment_task, graded_submission):
    activity.activity_type = ActivityTypeEnum.TYPE_ASSIGNMENT
    graded_submission.grade_snapshot = {"grade": {"max_grade": 0}}
    graded_submission.attempt_number = 2
    graded_submission.imagepit_passed = True
    await db.commit()
    attempt = (await call(STATUS)).json()["courses"][0]["chapters"][0]["lessons"][0]["assignment"]
    assert (attempt["state"], attempt["attempt_number"], attempt["passed_before"]) == ("unavailable", 2, True)
    graded_submission.grade_snapshot = None
    graded_submission.grade = 0
    assignment.grading_type = "PASS_FAIL"
    db.add(UserGroupResource(usergroup_id=9, resource_uuid="course_test", org_id=1))
    await db.commit()
    book = (await call(BOOK, "admin")).json()
    assert book["learners"][0]["results"][0]["display_grade"] == "Fail (0/100)"
    assert book["groups"] == [dict(id=10, name="会社 / 1月", user_ids=[2]), dict(id=9, name="親", user_ids=[])]
    assignment.ungraded = True
    await db.commit()
    assert (await call(BOOK, "admin")).json()["learners"][0]["results"][0]["display_grade"] is None


@pytest.mark.parametrize("case", json.loads(
    (Path(__file__).parents[1] / "fixtures" / "imagepit_lesson_sections.json").read_text()
), ids=lambda case: case["name"])
def test_section_ids_match_the_reader(case):
    from src.services.imagepit_learning.lessons import lesson_sections

    assert [
        {"id": key, "title": title} for key, title in lesson_sections(case["document"]["content"])
    ] == case["sections"]


async def test_postgres_reads_heading_nodes_only():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sqlalchemy.dialects import postgresql
    from src.services.imagepit_learning import lessons

    result = SimpleNamespace(all=lambda: [(1, {"type": "heading"}), (2, {"type": "heading"})])
    session = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=postgresql.dialect()), execute=AsyncMock(return_value=result),
    )
    blocks = await lessons._blocks(session, [1, 2])
    assert dict(blocks) == {1: [{"type": "heading"}], 2: [{"type": "heading"}]}
    statement, params = session.execute.await_args.args
    assert params == {"ids": [1, 2]}
    assert list(statement.selected_columns.keys()) == ["activity_id", "node"]


async def test_disabled_paths_and_course_states(call, db, monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi import HTTPException
    from src.services.imagepit_learning import outline

    await db.execute(delete(TrailRun))
    await db.commit()
    assert (await call(STATUS)).json()["courses"][0]["state"] == "not_started"
    assert (await call(BOOK, "admin")).json()["learners"] == []
    monkeypatch.setattr(outline, "check_org_plan", AsyncMock(side_effect=HTTPException(403)))
    assert (await call("learners/2/paths?org_id=1")).json() == []
    assert (await call(STATUS)).status_code == 404


async def test_unknown_completion_time_and_deleted_activity(call, db):
    db.add(TrailStep(trailrun_id=1, trail_id=1, activity_id=1, course_id=1, org_id=1, user_id=2,
                     complete=True, teacher_verified=False, grade="", creation_date="", update_date=""))
    db.add(UserAuditEvent(user_id=2, org_id=1, event_type=Event.ACTIVITY_COMPLETED, target_uuid="removed",
                          created_at=datetime(2027, 1, 1, tzinfo=timezone.utc), audit_metadata={"course_name": "研修"}))
    await db.commit()
    rows = (await call(EVENTS, body=dict(org_id=1))).json()["completed"]
    assert {row["activity_uuid"]: row["completed_at"] for row in rows} == {
        "activity_test": None, "removed": "2027-01-01T00:00:00Z",
    }
    assert (await call(STATUS)).json()["courses"][0]["state"] == "completed"


async def test_latest_grade_and_pending_work(call, db, assignment_task, user_submission):
    from sqlalchemy import text
    from src.db.courses.assignments import AssignmentUserSubmission, AssignmentUserSubmissionStatus

    assert (await call(BOOK, "admin")).json()["learners"][0]["results"][0]["display_grade"] is None
    await db.execute(text("CREATE TEMP TABLE assignmentusersubmission AS SELECT * FROM main.assignmentusersubmission"))
    for row_id, attempt, grade in ((31, 2, 0), (32, 1, 90)):
        db.add(AssignmentUserSubmission.model_validate(user_submission, update={
            "id": row_id, "attempt_number": attempt, "grade": grade,
            "submission_status": AssignmentUserSubmissionStatus.GRADED,
            "assignmentusersubmission_uuid": f"aus_legacy_{row_id}",
        }))
    await db.commit()
    grades = (await call(BOOK, "admin")).json()["learners"][0]["results"]
    assert [result["display_grade"] for result in grades] == ["0/100"]


async def test_admin_as_learner_can_open_restricted_lessons(call, db, activity, admin_user):
    activity.lock_type = "restricted"
    db.add(PathEnrollment(path_id=1, user_id=admin_user.id))
    await db.commit()
    status = (await call(f"learners/{admin_user.id}/paths/path_test?org_id=1", "admin")).json()
    assert status["courses"][0]["chapters"][0]["lessons"][0]["locked"] is False


async def test_selected_chapters_in_outline_and_status(call, db):
    from sqlmodel import select

    link = (await db.exec(select(PathCourse))).one()
    link.chapter_uuids = ["chapter_second"]
    db.add(Chapter(id=2, name="次の章", chapter_uuid="chapter_second", course_id=1, org_id=1))
    db.add(CourseChapter(course_id=1, chapter_id=2, org_id=1, order=2, creation_date="", update_date=""))
    await db.commit()
    for url in ("paths/path_test?org_id=1", STATUS):
        course = (await call(url)).json()["courses"][0]
        assert [ch["chapter_uuid"] for ch in course["chapters"]] == ["chapter_second"]
    saved = (await call("materials", body=MATERIALS)).json()["chapters"]
    assert saved["chapter_test"]["number"] == 1
    assert saved["chapter_test"]["lessons"][0]["activity_uuid"] == "activity_test"
