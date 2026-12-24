"""IMAGEPIT: what a learner studied on each day, through the API and the real services."""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlmodel import delete, select, update

from src.db.courses.activities import Activity, ActivitySubTypeEnum, ActivityTypeEnum
from src.db.courses.assignments import Assignment, AssignmentTask, AssignmentTaskTypeEnum, GradingTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.courses import Course
from src.db.imagepit_study import StudyRecord
from src.db.trail_runs import TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.db.user_audit_events import UserAuditEvent, UserAuditEventType
from src.db.usergroup_resources import UserGroupResource
from src.db.users import AnonymousUser, APITokenUser
from src.services.imagepit_study import records
from src.tests.services.test_imagepit_study_plan import (  # noqa: F401
    JST,
    NOW,
    add_course,
    add_lesson,
    api,
    clock,
    enforce_foreign_keys,
    entry,
    heading,
    path,
    people,
    plan,
    plan_body,
)

FIRST, SECOND = "section-手順", "section-確認"


@pytest.fixture
async def enrolled(db, path, plan):  # noqa: F811
    """The learner takes courses 1 to 3; course 2 also has a quiz and an exercise."""
    db.add(Trail(id=1, org_id=1, user_id=2, trail_uuid="trail_1"))
    for course_id in (1, 2, 3):
        db.add(TrailRun(id=course_id, trail_id=1, course_id=course_id, org_id=1, user_id=2,
                        creation_date=NOW, update_date=NOW))
    await add_work(db, 212, "理解度クイズ", ["QUIZ", "QUIZ"])
    await add_work(db, 213, "計画の演習", ["QUIZ", "FORM"])
    await db.commit()
    return plan


async def add_work(db, activity_id: int, name: str, tasks: list[str]) -> None:
    chapter_id = activity_id // 10
    await add_lesson(db, activity_id, chapter_id, name, None, activity_type=ActivityTypeEnum.TYPE_ASSIGNMENT,
                     activity_sub_type=ActivitySubTypeEnum.SUBTYPE_ASSIGNMENT_ANY, content={})
    place = {"org_id": 1, "course_id": chapter_id // 10, "chapter_id": chapter_id, "activity_id": activity_id}
    db.add(Assignment(id=activity_id, title=name, description="", grading_type=GradingTypeEnum.PERCENTAGE,
                      published=True, assignment_uuid=f"assignment_{activity_id}", **place))
    for order, kind in enumerate(tasks):
        db.add(AssignmentTask(title="設問", description="", hint="", assignment_type=AssignmentTaskTypeEnum[kind],
                              assignment_task_uuid=f"task_{activity_id}_{order}", assignment_id=activity_id,
                              creation_date=NOW, update_date=NOW, **place))


async def visit(api, section: str = FIRST, lesson: int = 211, *, who="learner", finished: bool = False):  # noqa: F811
    return await api(who, "POST", "sections", {
        "activity_uuid": f"activity_{lesson}", "section_id": section, "finished": finished,
    })


def log(db, event_type: str, target: str, at: datetime, user_id: int = 2, org_id: int = 1, **metadata) -> None:
    db.add(UserAuditEvent(user_id=user_id, org_id=org_id, event_type=event_type, target_uuid=target,
                          audit_metadata={"course_name": "チーム演習", **metadata}, created_at=at.astimezone(timezone.utc)))


async def complete(db, lesson: int, at: datetime, *, logged: bool = True, step: str | None = None) -> None:
    """What the app leaves behind when a learner finishes a lesson."""
    db.add(TrailStep(trailrun_id=lesson // 100, trail_id=1, activity_id=lesson, course_id=lesson // 100, org_id=1,
                     user_id=2, complete=True, teacher_verified=False, grade="",
                     creation_date=step or str(at.astimezone(timezone.utc).replace(tzinfo=None)), update_date=NOW))
    if logged:
        log(db, UserAuditEventType.ACTIVITY_COMPLETED, f"activity_{lesson}", at)
    await db.commit()


def grade(db, lesson: int, at: datetime, *, points: float = 80, passed: bool = True, max_grade: float = 100) -> None:
    log(db, UserAuditEventType.ASSIGNMENT_GRADED, f"assignment_{lesson}", at,
        grade=points, max_grade=max_grade, passed=passed)


def submit(db, lesson: int, at: datetime) -> None:
    log(db, UserAuditEventType.ASSIGNMENT_SUBMITTED, f"assignment_{lesson}", at)


async def days(api, who: str = "learner", plan_id: int = 1, start: str = "2027-05-03",  # noqa: F811
               end: str = "2027-06-13") -> dict[str, dict]:
    response = await api(who, "GET", f"plans/{plan_id}/days", start=start, end=end)
    assert response.status_code == 200, response.text
    return {day["date"][5:]: day for day in response.json()}


async def results(api, **window) -> dict[str, list[tuple]]:  # noqa: F811
    """Per day: the lesson, the section, the state and how it relates to the plan."""
    return {
        day: [(item["activity_name"], item["title"], item["state"], item["off_plan"]) for item in body["results"]]
        for day, body in (await days(api, **window)).items()
    }


# ── one day ─────────────────────────────────────────────────────────────


async def test_a_day_lists_sections_quizzes_and_exercises(api, db, enrolled, clock):  # noqa: F811
    for section in (FIRST, SECOND):
        assert (await visit(api, section)).status_code == 204
        assert (await visit(api, section, finished=True)).status_code == 204
    submit(db, 212, clock.now)
    grade(db, 212, clock.now)
    submit(db, 213, clock.now)
    grade(db, 213, clock.now, points=20, passed=False)
    await db.commit()

    body = await days(api)
    assert list(body) == ["05-11"]
    assert [(item["kind"], item["state"], item["activity_name"], item["title"]) for item in body["05-11"]["results"]] == [
        ("section", "read", "計画の教材", "手順"), ("section", "read", "計画の教材", "確認"),
        ("quiz", "passed", "理解度クイズ", ""), ("exercise", "failed", "計画の演習", ""),
    ]
    assert body["05-11"]["results"][0] == {
        "kind": "section", "state": "read", "off_plan": None, "course_name": "チーム演習", "course_uuid": "course_2",
        "chapter_name": "計画", "activity_uuid": "activity_211", "activity_name": "計画の教材",
        "section_id": FIRST, "title": "手順",
    }
    assert body["05-11"]["journal"] is None and body["05-11"]["carried"] is None


async def test_a_section_read_again_later_is_a_reread(api, enrolled, clock):  # noqa: F811
    await visit(api, finished=True)
    clock.now += timedelta(days=1)
    await visit(api)
    assert await results(api) == {
        "05-11": [("計画の教材", "手順", "read", None)],
        "05-12": [("計画の教材", "手順", "reread", "review")],
    }
    # Another look at a section that was only opened is no reread.
    await visit(api, SECOND)
    clock.now += timedelta(days=1)
    await visit(api, SECOND, finished=True)
    assert (await results(api, start="2027-05-13"))["05-13"] == [("計画の教材", "確認", "read", "extra")]
    assert (await results(api))["05-12"][1] == ("計画の教材", "確認", "learned", "extra")


async def test_the_same_report_twice_keeps_one_row(api, db, enrolled):  # noqa: F811
    for finished in (False, True, False, True):
        assert (await visit(api, finished=finished)).status_code == 204
    [record] = (await db.execute(select(StudyRecord))).scalars().all()
    assert (record.finished, record.study_date, record.org_id) == (True, date(2027, 5, 11), 1)
    assert (record.course_name, record.chapter_name, record.activity_name, record.title) == (
        "チーム演習", "計画", "計画の教材", "手順",
    )


async def test_two_reports_at_once_keep_one_row(db, enrolled, people, mock_request, monkeypatch):  # noqa: F811
    """The second request looked for the row before the first one had saved it."""
    data = records.StudySectionVisit(activity_uuid="activity_211", section_id=FIRST)
    await records.record_section(mock_request, db, people["learner"], data)

    execute, blind = db.execute, []

    async def first_look_finds_nothing(statement, *args, **kwargs):
        found = await execute(statement, *args, **kwargs)
        if "FROM imagepit_study_record" in str(statement) and not blind:
            blind.append(True)
            return await execute(select(StudyRecord).where(StudyRecord.id == -1))
        return found

    monkeypatch.setattr(db, "execute", first_look_finds_nothing)
    await records.record_section(mock_request, db, people["learner"], data.model_copy(update={"finished": True}))
    monkeypatch.undo()
    [record] = (await db.execute(select(StudyRecord))).scalars().all()
    assert blind and record.finished


async def test_the_day_changes_at_midnight_in_japan(api, enrolled, clock):  # noqa: F811
    clock.now = datetime(2027, 5, 11, 23, 59, tzinfo=JST)
    await visit(api)
    clock.now = datetime(2027, 5, 12, 0, 1, tzinfo=JST)
    await visit(api, SECOND)
    assert await results(api) == {
        "05-11": [("計画の教材", "手順", "learned", None)], "05-12": [("計画の教材", "確認", "learned", "extra")],
    }


# ── who is recorded ─────────────────────────────────────────────────────


async def test_only_enrolled_learners_are_recorded(api, db, enrolled):  # noqa: F811
    # Admins and other members preview the lesson: accepted, not kept.
    for who in ("admin", "outsider", "follower"):
        assert (await visit(api, who=who)).status_code == 204
    assert (await visit(api, who=AnonymousUser())).status_code == 401
    assert (await visit(api, who=APITokenUser(org_id=1))).status_code == 403
    assert (await visit(api, "section-ない")).status_code == 404
    assert (await visit(api, "")).status_code == 404
    assert (await visit(api, lesson=999)).status_code == 404

    await db.execute(update(Course).where(Course.id == 1).values(published=False))
    await db.execute(update(Activity).where(Activity.id == 221).values(published=False))
    # Course 3 is now for another group only.
    await db.execute(update(Course).where(Course.id == 3).values(public=False))
    db.add(UserGroupResource(usergroup_id=11, resource_uuid="course_3", org_id=1, creation_date=NOW, update_date=NOW))
    await db.commit()
    assert (await visit(api, lesson=111)).status_code == 204
    assert (await visit(api, lesson=221)).status_code == 204
    assert (await visit(api, lesson=311)).status_code == 403
    assert (await db.execute(select(StudyRecord))).first() is None


# ── finished lessons ────────────────────────────────────────────────────


async def test_a_finished_lesson_counts_as_read(api, db, enrolled, clock):  # noqa: F811
    await visit(api)
    clock.now += timedelta(days=1)
    await visit(api)
    await complete(db, 211, clock.now)
    assert await results(api) == {
        "05-11": [("計画の教材", "手順", "learned", None)],
        "05-12": [("計画の教材", "手順", "read", "extra"), ("計画の教材", "確認", "read", "extra")],
    }
    assert len((await db.execute(select(StudyRecord))).all()) == 2  # Nothing is written for it.
    clock.now += timedelta(days=1)
    await visit(api, SECOND)
    assert (await results(api))["05-13"] == [("計画の教材", "確認", "reread", "review")]


async def test_undoing_a_completion_leaves_what_was_read_through(api, db, enrolled, clock):  # noqa: F811
    await visit(api, finished=True)
    await visit(api, SECOND)
    await complete(db, 211, clock.now)
    assert [item[2] for item in (await results(api))["05-11"]] == ["read", "read"]

    await db.execute(delete(TrailStep))
    await db.commit()
    assert [item[2] for item in (await results(api))["05-11"]] == ["read", "learned"]

    await complete(db, 211, clock.now + timedelta(days=1))
    assert await results(api) == {
        "05-11": [("計画の教材", "手順", "read", None), ("計画の教材", "確認", "learned", None)],
        "05-12": [("計画の教材", "確認", "read", "extra")],
    }


async def test_old_completions_without_a_log_use_the_step(api, db, enrolled, clock):  # noqa: F811
    # The step keeps UTC as text: 15:30 there is half past midnight in Japan.
    await complete(db, 211, clock.now, logged=False, step="2027-05-10 15:30:00.123456")
    await complete(db, 221, clock.now, logged=False, step="unknown")
    assert await results(api) == {
        "05-11": [("計画の教材", "手順", "read", None), ("計画の教材", "確認", "read", None)],
    }
    await visit(api, lesson=221)
    assert (await results(api))["05-11"][-1] == ("実行の教材", "手順", "reread", "review")


async def test_lessons_without_sections_are_completed(api, db, enrolled, clock):  # noqa: F811
    await add_lesson(db, 112, 11, "紹介の動画", None, activity_type=ActivityTypeEnum.TYPE_VIDEO,
                     activity_sub_type=ActivitySubTypeEnum.SUBTYPE_VIDEO_HOSTED, content={})
    await complete(db, 112, clock.now)
    [item] = (await days(api))["05-11"]["results"]
    assert (item["kind"], item["state"], item["activity_name"], item["off_plan"]) == (
        "lesson", "completed", "紹介の動画", "extra",
    )


# ── hand-ins and grades ─────────────────────────────────────────────────


async def test_work_shows_on_the_day_it_is_handed_in_and_graded(api, db, enrolled, clock):  # noqa: F811
    monday = clock.now - timedelta(days=1)
    submit(db, 213, monday)
    grade(db, 213, clock.now, points=30, passed=False)
    grade(db, 213, clock.now + timedelta(hours=1), points=80)
    await db.commit()
    before = await results(api)
    assert before == {
        "05-10": [("計画の演習", "", "submitted", None)], "05-11": [("計画の演習", "", "passed", None)],
    }
    # Grading again and handing in again show on their own day.
    grade(db, 213, clock.now + timedelta(days=1), points=20, passed=False)
    submit(db, 213, clock.now + timedelta(days=2))
    submit(db, 212, clock.now + timedelta(days=2))
    await db.commit()
    assert await results(api) == before | {
        "05-12": [("計画の演習", "", "failed", None)],
        "05-13": [("理解度クイズ", "", "submitted", "extra"), ("計画の演習", "", "submitted", "review")],
    }


@pytest.mark.parametrize(("points", "max_grade", "passed"), [(0, 100, True), (0, 0, True), (90, 100, False)])
async def test_passing_follows_course_completion(api, db, enrolled, clock, points, max_grade, passed):  # noqa: F811
    grade(db, 212, clock.now, points=points, max_grade=max_grade, passed=passed)
    await db.commit()
    assert (await results(api))["05-11"] == [("理解度クイズ", "", "failed", None)]


# ── material that is gone, other people and organizations ───────────────


async def test_deleted_material_keeps_what_is_known(api, db, engine, enrolled, clock):  # noqa: F811
    await enforce_foreign_keys(db, engine)
    await visit(api, finished=True)
    await complete(db, 211, clock.now)
    await complete(db, 221, clock.now)
    submit(db, 212, clock.now)
    await db.commit()
    await db.execute(delete(Activity).where(Activity.course_id == 2))
    await db.commit()
    items = (await days(api))["05-11"]["results"]
    assert sorted((i["kind"], i["state"], i["course_name"], i["activity_name"], i["title"]) for i in items) == [
        ("assignment", "submitted", "チーム演習", "", ""),
        ("lesson", "completed", "チーム演習", "", ""),
        ("section", "read", "チーム演習", "計画の教材", "手順"),
    ]
    assert {(i["course_uuid"], i["activity_uuid"], i["off_plan"]) for i in items} == {(None, None, None)}


async def test_a_renamed_or_moved_lesson_uses_its_current_name(api, db, enrolled):  # noqa: F811
    await visit(api)
    await db.execute(update(Activity).where(Activity.id == 211).values(name="新しい名前"))
    await db.execute(delete(ChapterActivity).where(ChapterActivity.activity_id == 211))
    await db.commit()
    [item] = (await days(api))["05-11"]["results"]
    assert (item["activity_name"], item["chapter_name"], item["title"]) == ("新しい名前", "", "手順")


async def test_other_organizations_and_learners_stay_apart(api, db, enrolled, clock):  # noqa: F811
    for user_id, org_id in ((2, 2), (4, 1)):
        log(db, UserAuditEventType.ASSIGNMENT_SUBMITTED, "assignment_212", clock.now, user_id, org_id)
    await db.commit()
    assert await results(api) == {}


async def test_a_plan_covers_the_chapter_or_the_picked_lessons(api, db, enrolled, clock):  # noqa: F811
    clock.now = datetime(2027, 5, 13, 9, tzinfo=JST)
    for lesson in (121, 111, 211):
        await visit(api, lesson=lesson)
    assert (await results(api))["05-13"] == [
        ("入力条件の教材", "手順", "learned", None), ("期待する結果の教材", "手順", "learned", None),
        ("計画の教材", "手順", "learned", "extra"),
    ]


