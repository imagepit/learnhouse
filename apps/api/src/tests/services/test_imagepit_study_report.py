"""IMAGEPIT: what a learner has read and passed on a path, through the API and the real services."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event
from sqlmodel import delete, select, update

from src.db.courses.activities import Activity, ActivitySubTypeEnum, ActivityTypeEnum
from src.db.courses.assignments import Assignment, AssignmentTask, AssignmentUserSubmission
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.paths import Path, PathCourse, PathEnrollment
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.trail_steps import TrailStep
from src.db.user_audit_events import UserAuditEventType
from src.db.user_organizations import UserOrganization
from src.db.usergroup_resources import UserGroupResource
from src.db.usergroup_user import UserGroupUser
from src.db.users import AnonymousUser, APITokenUser
from src.services.imagepit_study import report
from src.services.paths.paths import _load_path_courses, get_my_paths, learner_path_progress
from src.tests.services.test_imagepit_study_plan import (  # noqa: F401
    JST,
    NOW,
    add_course,
    add_lesson,
    api,
    clock,
    heading,
    path,
    people,
    plan,
)
from src.tests.services.test_imagepit_study_records import (  # noqa: F401
    FIRST,
    SECOND,
    add_work,
    complete,
    enrolled,
    log,
    visit,
)

TODAY = datetime(2027, 5, 11, 12, tzinfo=JST)
KINDS = ("sections", "quizzes", "exercises")


def ago(days: int) -> datetime:
    return TODAY - timedelta(days=days)


@pytest.fixture
async def taking(db, enrolled):  # noqa: F811
    """The learner takes the path; course 2 has a quiz (212) and an exercise (213) of 100 points."""
    db.add(PathEnrollment(path_id=1, user_id=2, org_id=1, enrolled_at="2027-04-01T00:00:00+00:00"))
    await db.execute(update(AssignmentTask).values(max_grade_value=50))
    await db.commit()
    return enrolled


async def hand_in(db, lesson: int, status: str = "GRADED", *, grade: int = 0, attempt: int = 1, snapshot=None) -> None:
    """The latest attempt as the app keeps it: one row per assignment, reset by a retry."""
    row = (await db.execute(
        select(AssignmentUserSubmission).where(AssignmentUserSubmission.assignment_id == lesson)
    )).scalars().first() or AssignmentUserSubmission(
        user_id=2, assignment_id=lesson, assignmentusersubmission_uuid=f"submission_{lesson}", grade=0,
        creation_date=NOW, update_date=NOW,
    )
    row.submission_status, row.grade, row.attempt_number, row.grade_snapshot = status, grade, attempt, snapshot
    db.add(row)
    await db.commit()


async def grade(db, lesson: int, at: datetime, points: int, *, attempt: int = 1, current: bool = True) -> None:
    """A graded attempt: the audit log keeps it, the submission only while it is the latest."""
    log(db, UserAuditEventType.ASSIGNMENT_GRADED, f"assignment_{lesson}", at,
        grade=points, max_grade=100, passed=points >= 50, attempt_number=attempt)
    if current:
        await hand_in(db, lesson, grade=points, attempt=attempt)
    await db.commit()


async def read_report(api, who: str = "learner", path_uuid: str = "path_1") -> dict:  # noqa: F811
    url = f"reports/{path_uuid}" if who == "learner" else f"learners/2/reports/{path_uuid}"
    response = await api(who, "GET", url)
    assert response.status_code == 200, response.text
    body = response.json()
    # The chart always ends at the numbers above it.
    assert {kind: body["days"][-1][kind] for kind in KINDS} == {kind: body["counts"][kind]["done"] for kind in KINDS}
    assert (len(body["days"]), body["days"][-1]["date"]) == (29, body["today"])
    return body


def counts(item: dict) -> list[tuple[int, int]]:
    return [(item["counts"][kind]["done"], item["counts"][kind]["total"]) for kind in KINDS]


def growth(body: dict, kind: str) -> dict[str, int]:
    """The days on which a line rises, by how much; the first is what came before them."""
    values = [(day["date"][5:], day[kind]) for day in body["days"]]
    rises = {day: value - before for (_, before), (day, value) in zip(values, values[1:]) if value != before}
    return {"before": values[0][1], **rises}


def work(body: dict) -> dict[str, tuple]:
    return {
        item["name"]: (item["kind"], item["state"], item["passed"], item["passed_on"])
        for course in body["courses"] for chapter in course["chapters"] for item in chapter["work"]
    }


def lessons(body: dict, course: int = 2) -> dict[str, dict]:
    return {
        lesson["name"]: lesson for item in body["courses"] if item["course_uuid"] == f"course_{course}"
        for chapter in item["chapters"] for lesson in chapter["lessons"]
    }


# ── counts and growth ───────────────────────────────────────────────────


async def test_counts_and_growth_follow_what_was_read_and_passed(api, db, taking, clock):  # noqa: F811
    clock.now = ago(3)
    assert (await visit(api, FIRST)).status_code == 204
    assert (await visit(api, FIRST, finished=True)).status_code == 204
    clock.now = ago(1)
    for section in (FIRST, SECOND):
        assert (await visit(api, section, finished=True)).status_code == 204
    clock.now = TODAY
    assert (await visit(api, FIRST, 111)).status_code == 204  # Opened, not read through.
    await complete(db, 311, ago(28))
    await complete(db, 221, ago(27))
    await grade(db, 212, ago(0), 80)
    await grade(db, 213, ago(0), 20)

    body = await read_report(api)
    assert counts(body) == [(6, 10), (1, 1), (0, 1)]
    assert growth(body, "sections") == {"before": 2, "04-14": 2, "05-08": 1, "05-10": 1}
    assert growth(body, "quizzes") == {"before": 0, "05-11": 1}
    assert growth(body, "exercises") == {"before": 0}
    assert [(course["name"], course["required"], course["state"], counts(course)) for course in body["courses"]] == [
        ("チーム演習", True, "in_progress", [(4, 4), (1, 1), (0, 1)]),
        ("選択演習", False, "completed", [(2, 2), (0, 0), (0, 0)]),
        ("仕様の読み方", True, "in_progress", [(0, 4), (0, 0), (0, 0)]),
    ]
    assert [(chapter["name"], counts(chapter)) for chapter in body["courses"][0]["chapters"]] == [
        ("計画", [(2, 2), (1, 1), (0, 1)]), ("実行", [(2, 2), (0, 0), (0, 0)]),
    ]
    assert lessons(body)["計画の教材"] == {
        "activity_uuid": "activity_211", "name": "計画の教材", "locked": False, "read": {"done": 2, "total": 2},
        "sections": [
            {"section_id": FIRST, "title": "手順", "read": True, "read_on": "2027-05-08"},
            {"section_id": SECOND, "title": "確認", "read": True, "read_on": "2027-05-10"},
        ],
    }
    assert work(body) == {
        "理解度クイズ": ("quiz", "passed", True, "2027-05-11"), "計画の演習": ("exercise", "failed", False, None),
    }


async def test_finishing_a_lesson_reads_all_of_it_until_undone(api, db, taking):  # noqa: F811
    await add_lesson(db, 214, 21, "動画", None, content={}, activity_type=ActivityTypeEnum.TYPE_VIDEO,
                     activity_sub_type=ActivitySubTypeEnum.SUBTYPE_VIDEO_HOSTED, extra_metadata=None)
    assert (await visit(api, FIRST, finished=True)).status_code == 204
    await complete(db, 211, ago(2))
    await complete(db, 214, ago(2))
    body = await read_report(api)
    # A lesson without sections is one, and finishing came before reading it again.
    assert (counts(body)[0], growth(body, "sections")) == ((3, 11), {"before": 0, "05-09": 3})
    assert lessons(body)["動画"]["sections"] == [{"section_id": "", "title": "", "read": True, "read_on": "2027-05-09"}]

    await db.execute(delete(TrailStep))
    await db.commit()
    body = await read_report(api)
    assert (counts(body)[0], growth(body, "sections")) == ((1, 11), {"before": 0, "05-11": 1})


async def test_only_what_the_learner_has_to_take_counts(api, db, taking):  # noqa: F811
    """Required courses before they are started, electives once chosen; published material and points to win."""
    async def total():
        body = await read_report(api)
        return [course["course_uuid"][-1] for course in body["courses"]], [item[1] for item in counts(body)]

    assert await total() == (["2", "3", "1"], [10, 1, 1])
    await db.execute(delete(TrailRun).where(TrailRun.course_id.in_((1, 3))))
    await db.commit()
    assert await total() == (["2", "1"], [8, 1, 1])
    assert [course["state"] for course in (await read_report(api))["courses"]] == ["in_progress", "not_started"]

    await add_work(db, 222, "練習", ["QUIZ"])
    await add_work(db, 223, "配点なし", ["QUIZ"])
    await add_work(db, 224, "公開前の課題", ["QUIZ"])
    await add_lesson(db, 225, 22, "公開前の教材", [heading("準備中")], published=False)
    await db.flush()
    await db.execute(update(AssignmentTask).where(AssignmentTask.assignment_id == 223).values(max_grade_value=0))
    (await db.get(Assignment, 222)).ungraded = True
    (await db.get(Assignment, 224)).published = False
    await db.commit()
    assert await total() == (["2", "1"], [8, 1, 1])

    (await db.get(Activity, 211)).published = False
    (await db.get(Course, 1)).published = False
    await db.commit()
    assert await total() == (["2"], [2, 1, 1])


async def test_a_lesson_in_two_chapters_counts_once(api, db, taking):  # noqa: F811
    db.add(ChapterActivity(order=9, chapter_id=22, activity_id=211, course_id=2, org_id=1,
                           creation_date=NOW, update_date=NOW))
    # The course lists a chapter twice.
    db.add(CourseChapter(chapter_id=21, course_id=2, org_id=1, order=9, creation_date=NOW, update_date=NOW))
    await db.commit()
    body = await read_report(api)
    assert counts(body)[0] == (0, 10)
    assert [chapter["name"] for chapter in body["courses"][0]["chapters"]] == ["計画", "実行"]


async def test_days_change_at_midnight_in_japan(api, db, taking, clock):  # noqa: F811
    await grade(db, 212, datetime(2027, 5, 11, 23, 59, tzinfo=JST), 80)
    await complete(db, 211, datetime(2027, 5, 12, 0, 0, tzinfo=JST))
    clock.now = datetime(2027, 5, 12, 0, 1, tzinfo=JST)
    body = await read_report(api)
    assert (body["today"], growth(body, "quizzes")) == ("2027-05-12", {"before": 0, "05-11": 1})
    assert growth(body, "sections") == {"before": 0, "05-12": 2}
    # A server clock slightly ahead still leaves the chart at the count.
    clock.now = datetime(2027, 5, 11, 23, 59, tzinfo=JST)
    assert growth(await read_report(api), "sections") == {"before": 0, "05-11": 2}


# ── quizzes and exercises ───────────────────────────────────────────────


async def test_a_quiz_passed_twice_is_one_pass(api, db, taking):  # noqa: F811
    await grade(db, 212, ago(5), 80)
    await grade(db, 212, ago(1), 90, attempt=2)
    body = await read_report(api)
    assert (counts(body)[1], growth(body, "quizzes")) == ((1, 1), {"before": 0, "05-06": 1})
    assert (work(body)["理解度クイズ"], body["retaking"]) == (("quiz", "passed", True, "2027-05-06"), 0)


async def test_a_retry_never_takes_a_pass_back(api, db, taking):  # noqa: F811
    await grade(db, 212, ago(5), 80)
    for status, points, state in (("PENDING", 0, "retrying"), ("SUBMITTED", 0, "pending"), ("GRADED", 10, "failed")):
        if status == "GRADED":
            await grade(db, 212, ago(0), points, attempt=2)
        else:
            await hand_in(db, 212, status, attempt=2)
        body = await read_report(api)
        assert (counts(body)[1], growth(body, "quizzes")) == ((1, 1), {"before": 0, "05-06": 1}), status
        assert (work(body)["理解度クイズ"], body["retaking"]) == (("quiz", state, True, "2027-05-06"), 1)


async def test_a_regrade_decides_its_own_attempt(api, db, taking):  # noqa: F811
    await grade(db, 212, ago(5), 80)
    await grade(db, 212, ago(4), 10)
    body = await read_report(api)
    assert (counts(body)[1], growth(body, "quizzes"), body["retaking"]) == ((0, 1), {"before": 0}, 0)
    assert work(body)["理解度クイズ"] == ("quiz", "failed", False, None)
    # Raised again: it counts from the day it was first passed.
    await grade(db, 212, ago(3), 70)
    assert growth(await read_report(api), "quizzes") == {"before": 0, "05-06": 1}
    # Another attempt that passed keeps the pass.
    await grade(db, 212, ago(2), 60, attempt=2)
    await grade(db, 212, ago(1), 10, attempt=2)
    body = await read_report(api)
    assert (counts(body)[1], growth(body, "quizzes")) == ((1, 1), {"before": 0, "05-06": 1})


async def test_work_shows_where_the_latest_attempt_stands(api, db, taking):  # noqa: F811
    for (status, points, attempt, snapshot), state in {
        ("PENDING", 0, 1, None): "not_submitted", ("NOT_SUBMITTED", 0, 1, None): "not_submitted",
        ("SUBMITTED", 0, 1, None): "pending", ("LATE", 0, 2, None): "pending", ("PENDING", 0, 2, None): "retrying",
        ("GRADED", 0, 1, None): "failed", ("GRADED", 49, 1, None): "failed", ("GRADED", 50, 1, None): "passed",
    }.items():
        await hand_in(db, 213, status, grade=points, attempt=attempt, snapshot=snapshot)
        assert work(await read_report(api))["計画の演習"][1:3] == (state, state == "passed"), (status, points)
    # A saved grade that cannot be read proves nothing.
    await hand_in(db, 213, grade=100, snapshot={"grade": {"grade": 100}})
    assert work(await read_report(api))["計画の演習"][1:3] == ("failed", False)


async def test_a_grade_of_zero_is_no_pass(api, db, taking):  # noqa: F811
    log(db, UserAuditEventType.ASSIGNMENT_GRADED, "assignment_212", ago(1), grade=0, max_grade=100, passed=True, attempt_number=1)
    await hand_in(db, 212, "PENDING", attempt=2)
    assert counts(await read_report(api))[1] == (0, 1)


async def test_old_records_count_without_a_rise_in_the_chart(api, db, taking):  # noqa: F811
    await hand_in(db, 212, grade=80)
    await complete(db, 211, ago(0), logged=False, step="不明")
    body = await read_report(api)
    assert counts(body) == [(2, 10), (1, 1), (0, 1)]
    assert (growth(body, "sections"), growth(body, "quizzes")) == ({"before": 2}, {"before": 1})
    assert work(body)["理解度クイズ"] == ("quiz", "passed", True, None)
    assert {item["read_on"] for item in lessons(body)["計画の教材"]["sections"]} == {None}
    # Taking it again leaves the submission as the only trace of the pass.
    await db.execute(update(AssignmentUserSubmission).values(imagepit_passed=True))
    await hand_in(db, 212, "PENDING", attempt=2)
    body = await read_report(api)
    assert (counts(body)[1], growth(body, "quizzes"), body["retaking"]) == ((1, 1), {"before": 1}, 1)
    assert work(body)["理解度クイズ"] == ("quiz", "retrying", True, None)


# ── the path ────────────────────────────────────────────────────────────


async def test_the_percentage_is_the_one_of_the_path(api, db, taking, people, mock_request):  # noqa: F811
    async def shown():
        body = await read_report(api)
        [mine] = await get_my_paths(mock_request, 1, people["learner"], db)
        assert (body["percent"], body["courses_done"], body["courses_needed"]) == (
            mine.progress.percent, mine.progress.courses_done, mine.progress.courses_needed)
        return body["percent"], body["courses"][0]["state"]

    assert await shown() == (0, "in_progress")
    for lesson in (211, 212, 213, 221):
        await complete(db, lesson, ago(1))
    await grade(db, 212, ago(1), 80)
    await grade(db, 213, ago(1), 80)
    assert await shown() == (50, "completed")
    # An assignment that is open again takes the course with it.
    await hand_in(db, 212, "PENDING", attempt=2)
    await db.execute(update(TrailStep).where(TrailStep.activity_id == 212).values(complete=False))
    await db.execute(update(TrailRun).where(TrailRun.course_id == 1).values(status=StatusEnum.STATUS_PAUSED))
    await db.commit()
    assert await shown() == (0, "in_progress")
    body = await read_report(api)
    assert (counts(body)[1], body["retaking"], body["courses"][-1]["state"]) == ((1, 1), 1, "paused")


async def test_the_plan_of_the_day_is_linked(api, db, taking, clock):  # noqa: F811
    for who in ("learner", "follower", "admin"):
        assert (await read_report(api, who))["plan_id"] == taking["id"], who
    clock.now = ago(-3)  # The plan has no study on that day.
    assert (await read_report(api))["plan_id"] is None
    clock.now = TODAY
    await db.execute(delete(UserGroupUser))
    await db.commit()
    assert (await read_report(api))["plan_id"] is None


# ── lessons that are not open yet ───────────────────────────────────────


async def test_locked_lessons_give_away_only_how_many_sections_they_have(api, db, taking, people):  # noqa: F811
    async def locked():
        return {name for course in (1, 2) for name, item in lessons(await read_report(api), course).items() if item["locked"]}

    (await db.get(Activity, 211)).lock_type = "restricted"
    (await db.get(Chapter, 11)).lock_type = "restricted"
    (await db.get(Activity, 121)).lock_type = "authenticated"
    await complete(db, 211, ago(1))
    body = await read_report(api)
    assert counts(body)[0] == (2, 10)
    assert lessons(body)["計画の教材"] == {
        "activity_uuid": "activity_211", "name": "計画の教材", "locked": True, "read": {"done": 2, "total": 2},
        "sections": [],
    }
    assert await locked() == {"計画の教材", "入力条件の教材"}
    # A manager sees what the learner sees, even with more access of their own.
    assert await read_report(api, "admin") == await read_report(api, "leader") == body

    db.add(UserGroupResource(usergroup_id=10, resource_uuid="chapter_11", org_id=1, creation_date=NOW, update_date=NOW))
    await db.commit()
    assert await locked() == {"計画の教材"}
    # Access to the whole course opens every lock in it.
    db.add(UserGroupResource(usergroup_id=10, resource_uuid="course_2", org_id=1, creation_date=NOW, update_date=NOW))
    await db.commit()
    assert await locked() == set()


async def test_chapters_open_on_schedule(api, db, taking):  # noqa: F811
    (await db.get(Course, 2)).drip_settings = {"enabled": True, "anchor": "enrollment"}
    (await db.get(Chapter, 22)).drip_rule = {"require_previous": True}
    await db.commit()
    body = await read_report(api)
    assert [item["locked"] for item in lessons(body).values()] == [False, True]
    assert [item["locked"] for chapter in body["courses"][0]["chapters"] for item in chapter["work"]] == [False, False]
    for lesson in (211, 212, 213):
        await complete(db, lesson, ago(1))
    assert [item["locked"] for item in lessons(await read_report(api)).values()] == [False, False]


async def test_an_org_admin_who_studies_has_no_locks(api, db, taking):  # noqa: F811
    (await db.get(Activity, 211)).lock_type = "restricted"
    await db.execute(update(UserOrganization).where(UserOrganization.user_id == 2).values(role_id=1))
    await db.commit()
    assert not lessons(await read_report(api))["計画の教材"]["locked"]


async def test_a_course_the_learner_may_not_see_keeps_its_name(api, db, taking):  # noqa: F811
    (await db.get(Course, 1)).public = False
    db.add(UserGroupResource(usergroup_id=11, resource_uuid="course_1", org_id=1, creation_date=NOW, update_date=NOW))
    await db.commit()
    body = await read_report(api)
    assert counts(body)[0] == (0, 10)
    assert (body["courses"][-1]["name"], body["courses"][-1]["hidden"], body["courses"][-1]["chapters"]) == ("", True, [])
    assert counts(body["courses"][-1])[0] == (0, 4)


# ── who reads a report ──────────────────────────────────────────────────


async def test_the_learner_and_those_who_follow_them_read_the_same(api, db, taking):  # noqa: F811
    await complete(db, 211, ago(1))
    await grade(db, 212, ago(1), 80)
    mine = await read_report(api)
    for who in ("follower", "leader", "admin"):
        listed = await api(who, "GET", "learners/2/reports", org_id=1)
        assert listed.json() == [{"path_uuid": "path_1", "name": "新卒エンジニア研修"}], who
        assert await read_report(api, who) == mine, who
    assert (await api("learner", "GET", "reports", org_id=1)).json() == [
        {"path_uuid": "path_1", "name": "新卒エンジニア研修"},
    ]
    response = await api("learner", "GET", "reports/path_1")
    assert response.headers["Cache-Control"] == "private, no-store"


async def test_nobody_else_reads_a_report(api, db, taking):  # noqa: F811
    for who, status in {
        "learner": 403, "expired": 403, "outsider": 403, "poster": 403, "organizer": 403, "other_admin": 403,
        AnonymousUser: 401, APITokenUser: 403,
    }.items():
        user = who if isinstance(who, str) else who(org_id=1) if who is APITokenUser else who()
        for url, params in (("learners/2/reports", {"org_id": 1}), ("learners/2/reports/path_1", {})):
            assert (await api(user, "GET", url, **params)).status_code == status, (who, url)
        if who in ("learner", AnonymousUser, APITokenUser):
            continue
        # They do not take the path themselves.
        assert (await api(user, "GET", "reports", org_id=1)).json() == []
        assert (await api(user, "GET", "reports/path_1")).status_code == 404
    for who in ("learner", "follower"):
        assert (await api(who, "GET", "reports/missing")).status_code == 404
        assert (await api(who, "GET", "learners/2/reports/missing")).status_code == 404

    # Membership ran out: the learner keeps their report, managers lose it.
    await db.execute(update(UserGroupUser).where(UserGroupUser.user_id == 2).values(expires_at=ago(4000)))
    await db.commit()
    assert (await api("follower", "GET", "learners/2/reports/path_1")).status_code == 403
    assert (await read_report(api))["plan_id"] is None


async def test_managers_read_only_the_paths_of_their_groups(api, db, taking):  # noqa: F811
    """Those on the group's plan, and those assigned to the group: that links their courses."""
    courses = {2: (4, 5), 3: (4, 6), 4: (4,), 5: ()}
    for course_id in (4, 5, 6):
        await add_course(db, course_id, f"コース{course_id}", ["章"])
    for path_id, name in ((2, "別の研修"), (3, "配布した研修"), (4, "登録していない研修"), (5, "コースのない研修")):
        db.add(Path(id=path_id, org_id=1, name=name, path_uuid=f"path_{path_id}", published=True))
        if path_id != 4:
            db.add(PathEnrollment(path_id=path_id, user_id=2, org_id=1, enrolled_at=f"2027-04-0{path_id}T00:00:00+00:00"))
        for course_id in courses[path_id]:
            db.add(PathCourse(path_id=path_id, course_id=course_id, position=course_id, required=True))
    await db.commit()
    assigned = await api("admin", "POST", "../../usergroups/10/access", {"resource_uuids": ["path_3", "path_4"]})
    assert {item["result"] for item in assigned.json()["results"]} == {"linked"}
    # The other group has the missing course: neither has the whole path.
    assert (await api("admin", "POST", "../../usergroups/11/access", {"resource_uuids": ["course_5"]})).status_code == 200

    async def names(who, url="learners/2/reports"):
        return [item["name"] for item in (await api(who, "GET", url, org_id=1)).json()]

    everything = ["コースのない研修", "配布した研修", "別の研修", "新卒エンジニア研修"]
    assert await names("learner", "reports") == everything
    assert await names("admin") == everything
    assert await names("follower") == ["配布した研修", "新卒エンジニア研修"]
    assert (await api("follower", "GET", "learners/2/reports/path_2")).status_code == 404
    assert (await api("admin", "GET", "learners/2/reports/path_4")).status_code == 404
    empty = await read_report(api, "admin", "path_5")
    assert (empty["percent"], counts(empty), empty["courses"]) == (0, [(0, 0)] * 3, [])


async def test_no_reports_while_paths_are_off(api, taking, monkeypatch):  # noqa: F811
    async def refuse(*args, **kwargs):
        raise report.HTTPException(403, "Paths are not included")

    monkeypatch.setattr(report, "check_org_plan", refuse)
    assert (await api("learner", "GET", "reports", org_id=1)).json() == []
    assert (await api("learner", "GET", "reports/path_1")).status_code == 404


async def test_more_courses_take_no_more_queries(api, db, engine, taking, monkeypatch):  # noqa: F811
    # The percentage is upstream's calculation. Everything else reads all courses at once.
    _, completed, progress = await learner_path_progress(db, await db.get(Path, 1), 2)

    async def upstream(session, path, user_id):  # noqa: F811
        return await _load_path_courses(session, path), completed, progress

    monkeypatch.setattr(report, "learner_path_progress", upstream)

    async def queries() -> int:
        seen = []

        def note(connection, cursor, statement, *_):
            seen.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", note)
        try:
            await read_report(api)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", note)
        return len(seen)

    before = await queries()
    for course_id in range(4, 9):
        await add_course(db, course_id, f"追加{course_id}", ["前半", "後半"])
        await add_work(db, course_id * 100 + 12, f"クイズ{course_id}", ["QUIZ"])
        db.add(PathCourse(path_id=1, course_id=course_id, position=course_id, required=True))
    await db.commit()
    assert await queries() == before
