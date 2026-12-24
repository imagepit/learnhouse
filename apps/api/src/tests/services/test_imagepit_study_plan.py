"""IMAGEPIT study plans, through the API and the real services."""
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path as FilePath
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.activities import Activity, ActivitySubTypeEnum, ActivityTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.imagepit_study import StudyDay, StudyPlan
from src.db.paths import Path, PathCourse
from src.db.usergroup_extras import UserGroupManager
from src.db.usergroup_resources import UserGroupResource
from src.db.usergroup_user import UserGroupUser
from src.db.users import AnonymousUser, APITokenUser, PublicUser
from src.router import v1_router
from src.security import auth
from src.security.auth import get_current_user
from src.services.imagepit_study import access, journals, lessons, plans
from src.tests.services.test_usergroups_v2_core import mkgroup, mkuser

NOW = str(datetime.now())
JST = timezone(timedelta(hours=9))
# Tuesday 2027-05-11, noon in Japan.
NOON = datetime(2027, 5, 11, 12, tzinfo=JST)
SECTION_CASES = json.loads(
    (FilePath(__file__).parents[1] / "fixtures" / "imagepit_lesson_sections.json").read_text()
)


def heading(title: str, level: int = 2) -> dict:
    return {"type": "heading", "attrs": {"level": level}, "content": [{"type": "text", "text": title}]}


async def add_course(db, course_id: int, name: str, chapters: list[str], org_id: int = 1, **fields) -> None:
    """Course ``n`` with chapters ``n1``, ``n2``... and one two-section reader lesson each."""
    db.add(Course(id=course_id, name=name, org_id=org_id, course_uuid=f"course_{course_id}", creation_date=NOW,
                  update_date=NOW, **{"public": True, "published": True, "open_to_contributors": False, **fields}))
    for order, chapter_name in enumerate(chapters, 1):
        chapter_id = course_id * 10 + order
        db.add(Chapter(id=chapter_id, name=chapter_name, org_id=org_id, course_id=course_id,
                       chapter_uuid=f"chapter_{chapter_id}", creation_date=NOW, update_date=NOW))
        db.add(CourseChapter(chapter_id=chapter_id, course_id=course_id, org_id=org_id, order=order,
                             creation_date=NOW, update_date=NOW))
        await add_lesson(db, chapter_id * 10 + 1, chapter_id, f"{chapter_name}の教材", [heading("手順"), heading("確認")])


async def add_lesson(db, activity_id: int, chapter_id: int, name: str, blocks: list | None, **fields) -> None:
    course_id = chapter_id // 10
    db.add(Activity(**{
        "id": activity_id, "name": name, "org_id": 1, "course_id": course_id, "published": True,
        "activity_type": ActivityTypeEnum.TYPE_DYNAMIC,
        "activity_sub_type": ActivitySubTypeEnum.SUBTYPE_DYNAMIC_PAGE,
        "content": {"type": "doc", "content": blocks}, "extra_metadata": {"reader_layout": "sections"},
        "activity_uuid": f"activity_{activity_id}", "creation_date": NOW, "update_date": NOW, **fields,
    }))
    db.add(ChapterActivity(order=activity_id % 10, chapter_id=chapter_id, activity_id=activity_id,
                           course_id=course_id, org_id=1, creation_date=NOW, update_date=NOW))


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=NOON)
    for module in (access, journals):
        monkeypatch.setattr(module, "utcnow", lambda: state.now)
    monkeypatch.delenv(access.TIMEZONE_ENV, raising=False)
    return state


@pytest.fixture
async def people(db, org, other_org, admin_user, regular_user, clock):
    users = {"admin": admin_user, "learner": regular_user}
    names = ("expired", "outsider", "poster", "follower", "organizer", "leader")
    for user_id, name in enumerate(names, 3):
        users[name] = await mkuser(db, user_id, f"{name}@example.com")
    users["other_admin"] = await mkuser(db, 20, "admin@example.org", org_id=2, role_id=1)
    await mkgroup(db, 9, "全社")
    await mkgroup(db, 10, "新卒研修", parent_id=9)
    await mkgroup(db, 11, "別のグループ")
    for user_id, group_id, fields in (
        (2, 10, {"sources": ["inherited"]}),
        (3, 10, {"expires_at": datetime.now(timezone.utc) - timedelta(minutes=1)}),
        (4, 11, {}),
    ):
        db.add(UserGroupUser(usergroup_id=group_id, user_id=user_id, org_id=1, **fields))
    # Members, progress and post rights of each manager; the leader runs the parent group.
    for user_id, group_id, rights in ((5, 10, (0, 0, 1)), (6, 10, (0, 1, 0)), (7, 10, (1, 0, 0)), (8, 9, (1, 1, 0))):
        db.add(UserGroupManager(
            usergroup_id=group_id, user_id=user_id, org_id=1,
            can_manage_members=bool(rights[0]), can_view_progress=bool(rights[1]), can_post=bool(rights[2]),
        ))
    await db.commit()
    return {name: PublicUser.model_validate(user, from_attributes=True) for name, user in users.items()}


@pytest.fixture
async def path(db, people):
    await add_course(db, 1, "仕様の読み方", ["入力条件", "期待する結果"])
    await add_course(db, 2, "チーム演習", ["計画", "実行"])
    await add_course(db, 3, "選択演習", ["発展"])
    path = Path(id=1, org_id=1, name="新卒エンジニア研修", path_uuid="path_1", published=True)
    db.add(path)
    for position, (course_id, required) in enumerate(((2, True), (3, False), (1, True))):
        db.add(PathCourse(path_id=1, course_id=course_id, position=position, required=required))
    await db.commit()
    return path


@pytest.fixture
async def api(engine, people, monkeypatch):
    """Call the real API as one of ``people``: ``await api("learner", "GET", "plans", org_id=1)``."""
    async def session():
        async with AsyncSession(engine, expire_on_commit=False) as request_session:
            yield request_session

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = session

    async def call(who, method: str, url: str, body: dict | None = None, **params):
        user = people.get(who, who) if isinstance(who, str) else who
        app.dependency_overrides[get_current_user] = lambda: user
        # The router's sign-in check calls it directly.
        monkeypatch.setattr(auth, "get_current_user", AsyncMock(return_value=user))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, f"/api/v1/imagepit/study/{url}", json=body, params=params)

    return call


async def enforce_foreign_keys(db, engine) -> None:
    """SQLite ignores ON DELETE unless asked, outside a transaction."""
    await db.commit()
    async with engine.connect() as connection:
        await (await connection.get_raw_connection()).driver_connection.execute("PRAGMA foreign_keys=ON")


def entry(day: str, chapter: int, theme: str = "", sections: list[tuple[int, str]] = ()) -> dict:
    return {
        "date": f"2027-05-{day}", "course_uuid": f"course_{chapter // 10}", "chapter_uuid": f"chapter_{chapter}",
        "theme": theme, "sections": [{"activity_uuid": f"activity_{a}", "section_id": s} for a, s in sections],
    }


def plan_body(*entries: dict, holidays: list[dict] = (), **fields) -> dict:
    return {"path_uuid": "path_1", "name": "2027年度 新卒研修",
            "schedule": {"entries": list(entries), "holidays": list(holidays)}, **fields}


def update_body(version: int, *entries: dict, today: str = "2027-05-11", holidays: list[dict] = ()) -> dict:
    return {"version": version, "name": "2027年度 新卒研修", "today": today,
            "schedule": {"entries": list(entries), "holidays": list(holidays)}}


@pytest.fixture
async def plan(api, path):
    response = await api("admin", "POST", "groups/10/plans", plan_body(
        entry("10", 21, "担当の確認"), entry("11", 21, "条件の整理", [(211, "section-手順")]),
        entry("12", 22), entry("13", 11), entry("13", 12),
        holidays=[{"date": "2027-05-05", "name": "こどもの日"}, {"date": "2027-05-14", "name": "創立記念日"}],
    ))
    assert response.status_code == 201, response.text
    return response.json()


async def window(api, plan_id: int, who: str = "learner", start: str = "2027-05-03", end: str = "2027-06-13") -> dict:
    response = await api(who, "GET", f"plans/{plan_id}", start=start, end=end)
    assert response.status_code == 200, response.text
    return response.json()


def refusal(response) -> tuple:
    detail = response.json()["detail"]
    return response.status_code, detail["code"], detail.get("date")


# ── dates ───────────────────────────────────────────────────────────────


def test_the_training_day_changes_at_midnight_in_japan(monkeypatch):
    monkeypatch.delenv(access.TIMEZONE_ENV, raising=False)
    assert access.study_date(datetime(2027, 5, 11, 14, 59, 59, tzinfo=timezone.utc)) == date(2027, 5, 11)
    assert access.study_date(datetime(2027, 5, 11, 15, 0)) == date(2027, 5, 12)
    monkeypatch.setenv(access.TIMEZONE_ENV, " America/New_York ")
    assert access.study_date(datetime(2027, 5, 11, 3, 0)) == date(2027, 5, 10)


@pytest.mark.parametrize("name", ["Asia/Nowhere", "../etc/passwd", "UTC+9"])
def test_an_unknown_time_zone_is_an_error(monkeypatch, name):
    monkeypatch.setenv(access.TIMEZONE_ENV, name)
    with pytest.raises(RuntimeError, match=access.TIMEZONE_ENV):
        access.study_today()


async def test_day_states_follow_the_training_day(api, plan, clock):
    async def states():
        body = await window(api, plan["id"])
        return body["today"], [day["state"] for day in body["days"]]

    assert await states() == ("2027-05-11", ["done", "current", "planned", "planned"])
    clock.now = datetime(2027, 5, 11, 23, 59, 59, tzinfo=JST)
    assert await states() == ("2027-05-11", ["done", "current", "planned", "planned"])
    clock.now += timedelta(seconds=1)
    assert await states() == ("2027-05-12", ["done", "done", "current", "planned"])


# ── who may see and change a plan ───────────────────────────────────────


async def test_only_current_members_and_progress_managers_read_a_plan(api, db, plan):
    url, dates = f"plans/{plan['id']}", {"start": "2027-05-10", "end": "2027-05-14"}
    for who, status in {
        "learner": 200, "admin": 200, "follower": 200, "leader": 200,
        "expired": 403, "outsider": 403, "poster": 403, "organizer": 403, "other_admin": 403,
        AnonymousUser: 401, APITokenUser: 403,
    }.items():
        user = who if isinstance(who, str) else who(org_id=1) if who is APITokenUser else who()
        assert (await api(user, "GET", url, **dates)).status_code == status, who
        listed = await api(user, "GET", "groups/10/plans")
        assert listed.status_code == (403 if who == "learner" else status), who
    assert (await api("admin", "GET", "plans/999", **dates)).status_code == 404

    mine = await api("learner", "GET", "plans", org_id=1)
    item = {name: plan[name] for name in ("id", "name", "first_date", "last_date", "today")}
    assert mine.json() == [{**item, "closed": False, "edit_group_id": None}]
    assert mine.headers["Cache-Control"] == "private, no-store"
    for who in ("expired", "outsider", "admin", "other_admin"):
        assert (await api(who, "GET", "plans", org_id=1)).json() == []
    assert (await api("learner", "GET", "plans", org_id=2)).json() == []


async def test_only_member_managers_change_a_plan(api, plan):
    draft = {"path_uuid": "path_1", "start_date": "2027-06-01", "weekdays": [1]}
    for who in ("learner", "expired", "outsider", "poster", "follower", "other_admin"):
        for method, url, body, params in (
            ("POST", "groups/10/plans", plan_body(entry("20", 21)), {}),
            ("POST", "groups/10/draft", draft, {}),
            ("GET", "groups/10/courses", None, {"path_uuid": "path_1"}),
            ("GET", "groups/10/sections", None, {"path_uuid": "path_1", "chapter_uuid": "chapter_21"}),
            ("PUT", f"plans/{plan['id']}", update_body(1, entry("20", 21)), {}),
            ("DELETE", f"plans/{plan['id']}", None, {"version": 1}),
        ):
            assert (await api(who, method, url, body, **params)).status_code == 403, (who, method, url)
    for version, who in enumerate(("organizer", "leader", "admin"), 1):
        saved = await api(who, "PUT", f"plans/{plan['id']}", update_body(version, entry("20", 21)))
        assert (saved.status_code, saved.json()["version"]) == (200, version + 1)


# ── drafting ────────────────────────────────────────────────────────────


async def test_draft_places_required_courses_in_path_order(api, path):
    async def draft(**fields):
        body = {"path_uuid": "path_1", "start_date": "2027-04-28", "weekdays": [0, 1, 2, 3, 4], **fields}
        return await api("organizer", "POST", "groups/10/draft", body)

    golden_week = [{"date": f"2027-{day}", "name": ""} for day in ("04-29", "05-03", "05-04", "05-05")]
    placed = (await draft(holidays=golden_week, days_per_chapter=2)).json()
    assert [(item["date"][5:], item["course_name"], item["chapter_name"]) for item in placed] == [
        ("04-28", "チーム演習", "計画"), ("04-30", "チーム演習", "計画"),
        ("05-06", "チーム演習", "実行"), ("05-07", "チーム演習", "実行"),
        ("05-10", "仕様の読み方", "入力条件"), ("05-11", "仕様の読み方", "入力条件"),
        ("05-12", "仕様の読み方", "期待する結果"), ("05-13", "仕様の読み方", "期待する結果"),
    ]
    with_elective = (await draft(elective_uuids=["course_3"])).json()
    assert [item["chapter_uuid"] for item in with_elective] == [
        "chapter_21", "chapter_22", "chapter_31", "chapter_11", "chapter_12",
    ]
    assert refusal(await draft(elective_uuids=["course_99"]))[1] == "STUDY_MATERIAL_UNAVAILABLE"
    assert (await draft(weekdays=[7])).status_code == 422
    # No room: 240 study days on Mondays only, and a start at the end of the calendar.
    assert refusal(await draft(weekdays=[0], days_per_chapter=60))[1] == "STUDY_PLAN_TOO_LONG"
    assert refusal(await draft(start_date="9999-12-31"))[1] == "STUDY_PLAN_TOO_LONG"


async def test_draft_limits(api, db, path, monkeypatch):
    monkeypatch.setattr(plans, "MAX_ENTRIES", 3)
    body = {"path_uuid": "path_1", "start_date": "2027-04-28", "weekdays": [0]}
    assert refusal(await api("admin", "POST", "groups/10/draft", body))[1] == "STUDY_PLAN_TOO_LONG"
    await db.execute(delete(CourseChapter))
    await db.commit()
    assert refusal(await api("admin", "POST", "groups/10/draft", body))[1] == "STUDY_PLAN_EMPTY"


async def test_only_material_of_a_visible_path_is_offered(api, db, path):
    async def courses(who="organizer", path_uuid="path_1", group_id=10):
        return await api(who, "GET", f"groups/{group_id}/courses", path_uuid=path_uuid)

    offered = (await courses()).json()
    assert [(item["name"], item["required"], len(item["chapters"])) for item in offered] == [
        ("チーム演習", True, 2), ("選択演習", False, 1), ("仕様の読み方", True, 2),
    ]
    # A draft course and a course behind another group are for authors only.
    (await db.get(Course, 2)).published = False
    restricted = await db.get(Course, 1)
    restricted.public = False
    db.add(UserGroupResource(usergroup_id=11, resource_uuid="course_1", org_id=1, creation_date=NOW, update_date=NOW))
    # Another organization's path, and another organization's course in this one.
    db.add(Path(id=2, org_id=2, name="他社", path_uuid="path_2", public=True, published=True))
    await add_course(db, 4, "他社コース", ["章"], org_id=2)
    db.add(PathCourse(path_id=1, course_id=4, position=9))
    await db.commit()
    assert [item["name"] for item in (await courses()).json()] == ["選択演習"]
    assert [item["name"] for item in (await courses("admin")).json()] == ["チーム演習", "選択演習", "仕様の読み方"]
    assert (await courses(path_uuid="path_2")).status_code == 404
    assert (await courses(path_uuid="missing")).status_code == 404
    path.published = False
    await db.commit()
    assert (await courses()).status_code == 404
    assert (await courses("admin")).status_code == 200


async def test_section_choices_skip_unpublished_lessons(api, db, path):
    await add_lesson(db, 212, 21, "動画", None, activity_type=ActivityTypeEnum.TYPE_VIDEO, content={},
                     activity_sub_type=ActivitySubTypeEnum.SUBTYPE_VIDEO_HOSTED, extra_metadata=None)
    await add_lesson(db, 213, 21, "非公開", [heading("準備中")], published=False)
    await add_lesson(db, 214, 21, "見出しなし", [heading("大見出し", 1)])
    await add_lesson(db, 215, 21, "通常表示", [heading("分割しない")], extra_metadata={})
    await add_lesson(db, 216, 21, "空の教材", None, content={})
    await db.commit()
    params = {"path_uuid": "path_1", "chapter_uuid": "chapter_21"}
    choices = (await api("organizer", "GET", "groups/10/sections", **params)).json()
    assert [(item["activity_name"], item["section_id"], item["title"]) for item in choices] == [
        ("計画の教材", "section-手順", "手順"), ("計画の教材", "section-確認", "確認"),
        ("動画", "", ""), ("見出しなし", "", ""), ("通常表示", "", ""), ("空の教材", "", ""),
    ]
    params["chapter_uuid"] = "chapter_99"
    assert (await api("organizer", "GET", "groups/10/sections", **params)).status_code == 404


# ── saving ──────────────────────────────────────────────────────────────


async def test_create_keeps_order_themes_and_sections(api, plan):
    assert {key: plan[key] for key in ("name", "path_name", "version", "first_date", "last_date", "today")} == {
        "name": "2027年度 新卒研修", "path_name": "新卒エンジニア研修", "version": 1,
        "first_date": "2027-05-10", "last_date": "2027-05-13", "today": "2027-05-11",
    }
    body = await window(api, plan["id"])
    assert [holiday["name"] for holiday in body["holidays"]] == ["こどもの日", "創立記念日"]
    whole, partial = body["days"][0]["entries"][0], body["days"][1]["entries"][0]
    assert (whole["theme"], whole["chapter_number"], whole["whole_chapter"]) == ("担当の確認", 1, True)
    assert [item["title"] for item in whole["sections"]] == ["手順", "確認"]
    assert not partial["whole_chapter"]
    assert partial["sections"] == [{
        "activity_uuid": "activity_211", "section_id": "section-手順",
        "activity_name": "計画の教材", "title": "手順", "missing": False,
    }]
    assert [item["chapter_uuid"] for item in body["days"][3]["entries"]] == ["chapter_11", "chapter_12"]


async def test_create_refuses_invalid_schedules(api, path):
    async def create(*entries, holidays=(), **fields):
        return await api("admin", "POST", "groups/10/plans", plan_body(*entries, holidays=holidays, **fields))

    # A chapter outside the path, and a chapter of another course.
    assert refusal(await create(entry("20", 41))) == (422, "STUDY_MATERIAL_UNAVAILABLE", "2027-05-20")
    crossed = {**entry("21", 21), "course_uuid": "course_1"}
    assert refusal(await create(crossed)) == (422, "STUDY_MATERIAL_UNAVAILABLE", "2027-05-21")
    foreign = entry("22", 21, sections=[(111, "section-手順")])
    assert refusal(await create(foreign)) == (422, "STUDY_SECTION_UNAVAILABLE", "2027-05-22")
    closed = [{"date": "2027-05-20", "name": "休講"}]
    assert refusal(await create(entry("20", 21), holidays=closed)) == (422, "STUDY_HOLIDAY_CONFLICT", "2027-05-20")
    assert refusal(await create())[1] == "STUDY_PLAN_EMPTY"
    far = {**entry("20", 21), "date": "2031-01-01"}
    assert refusal(await create(entry("20", 21), far))[1] == "STUDY_PLAN_TOO_LONG"
    assert (await create(entry("20", 21), name="  ")).status_code == 422
    assert (await create(entry("20", 21), path_uuid="missing")).status_code == 404
    assert (await api("admin", "GET", "groups/10/plans")).json() == []


async def test_a_group_has_one_plan_per_path(api, plan):
    again = await api("admin", "POST", "groups/10/plans", plan_body(entry("20", 21)))
    assert refusal(again)[:2] == (409, "STUDY_PLAN_EXISTS")
    assert (await api("admin", "POST", "groups/11/plans", plan_body(entry("20", 21)))).status_code == 201
    assert len((await api("outsider", "GET", "plans", org_id=1)).json()) == 1


async def test_update_replaces_only_days_after_today(api, plan):
    url = f"plans/{plan['id']}"
    moved = update_body(
        1, entry("12", 11), entry("17", 22, "移動した日", [(221, "section-確認"), (221, "section-確認")]),
        holidays=[{"date": "2027-05-13", "name": "休講"}],
    )
    assert (await api("admin", "PUT", url, moved)).json()["last_date"] == "2027-05-17"
    body = await window(api, plan["id"])
    assert [(day["date"][8:], day["entries"][0]["chapter_name"]) for day in body["days"]] == [
        ("10", "計画"), ("11", "計画"), ("12", "入力条件"), ("17", "実行"),
    ]
    assert [item["title"] for item in body["days"][3]["entries"][0]["sections"]] == ["確認"]
    assert [holiday["name"] for holiday in body["holidays"]] == ["こどもの日", "休講"]

    # Started days cannot be added, changed or closed.
    for schedule in (update_body(2, entry("11", 21)), update_body(2, holidays=[{"date": "2027-05-10"}])):
        assert refusal(await api("admin", "PUT", url, schedule))[1] == "STUDY_DAY_STARTED"
    # Removing every later day keeps the started ones.
    assert (await api("admin", "PUT", url, update_body(2))).json()["last_date"] == "2027-05-11"
    # The name can change at any time, on its own.
    renamed = {"version": 3, "name": " 改称 ", "today": "2027-05-11"}
    assert (await api("admin", "PUT", url, renamed)).json()["name"] == "改称"
    assert len((await window(api, plan["id"]))["days"]) == 2


async def test_conflicting_saves_are_refused(api, db, plan, clock, monkeypatch):
    url = f"plans/{plan['id']}"
    assert (await api("admin", "PUT", url, update_body(1, entry("20", 21)))).status_code == 200
    assert refusal(await api("leader", "PUT", url, update_body(1, entry("21", 21))))[:2] == (409, "STUDY_PLAN_CHANGED")
    # The editor was opened before midnight: the 12th has started since.
    clock.now += timedelta(hours=12)
    assert refusal(await api("admin", "PUT", url, update_body(2, entry("20", 21))))[1] == "STUDY_PLAN_CHANGED"
    # Two saves passed the first check together: the second one changes nothing.
    stale = StudyPlan(**{**(await db.get(StudyPlan, plan["id"])).model_dump(), "version": 1})
    late = update_body(1, entry("25", 21), today="2027-05-12")
    with monkeypatch.context() as patch:
        patch.setattr(plans, "_load_plan", AsyncMock(return_value=stale))
        assert refusal(await api("leader", "PUT", url, late))[1] == "STUDY_PLAN_CHANGED"
    assert (await window(api, plan["id"]))["days"][-1]["date"] == "2027-05-20"


async def test_a_plan_is_deleted_only_before_it_starts(api, db, engine, plan, clock):
    await enforce_foreign_keys(db, engine)
    url = f"plans/{plan['id']}"
    assert refusal(await api("admin", "DELETE", url, version=1))[:2] == (409, "STUDY_PLAN_STARTED")
    clock.now = datetime(2027, 5, 9, 23, 59, tzinfo=JST)
    assert refusal(await api("admin", "DELETE", url, version=9))[:2] == (409, "STUDY_PLAN_CHANGED")
    assert (await api("admin", "DELETE", url, version=1)).status_code == 204
    assert (await db.execute(select(StudyDay))).all() == []
    assert (await api("learner", "GET", "plans", org_id=1)).json() == []


# ── material that changes after the plan is saved ───────────────────────


async def test_past_days_keep_the_names_of_deleted_material(api, db, engine, plan):
    await enforce_foreign_keys(db, engine)
    await db.execute(delete(Activity).where(Activity.id == 211))
    await db.execute(delete(Course).where(Course.id == 1))
    await db.commit()
    days = (await window(api, plan["id"]))["days"]
    lesson = days[1]["entries"][0]
    assert (lesson["course_uuid"], lesson["sections"][0]["missing"]) == ("course_2", True)
    assert (lesson["sections"][0]["activity_name"], lesson["sections"][0]["title"]) == ("計画の教材", "手順")
    assert days[0]["entries"][0]["sections"] == []
    course = days[3]["entries"][0]
    assert (course["course_uuid"], course["chapter_uuid"], course["chapter_number"]) == (None, None, None)
    assert (course["course_name"], course["chapter_name"], course["sections"]) == ("仕様の読み方", "入力条件", [])


async def test_edited_headings_and_lost_access_do_not_block_other_changes(api, db, plan):
    url = f"plans/{plan['id']}"
    chosen = entry("18", 21, sections=[(211, "section-手順")])
    assert (await api("admin", "PUT", url, update_body(1, chosen))).status_code == 200
    lesson = await db.get(Activity, 211)
    lesson.content = {"type": "doc", "content": [heading("改題した手順")]}
    lesson.name = "計画の教材（改訂）"
    course = await db.get(Course, 2)
    course.published = False
    await db.commit()
    # The organizer cannot open the draft course but may still move its days.
    moved = await api("organizer", "PUT", url, update_body(2, {**chosen, "date": "2027-05-19"}))
    assert moved.status_code == 200, moved.text
    section = (await window(api, plan["id"]))["days"][-1]["entries"][0]["sections"][0]
    assert section == {"activity_uuid": "activity_211", "section_id": "section-手順", "title": "手順",
                       "activity_name": "計画の教材（改訂）", "missing": False}
    # A course taken out of the path cannot be scheduled again.
    await db.execute(delete(PathCourse).where(PathCourse.course_id == 2))
    await db.commit()
    assert refusal(await api("admin", "PUT", url, update_body(3, chosen)))[1] == "STUDY_MATERIAL_UNAVAILABLE"


# ── reading ─────────────────────────────────────────────────────────────


async def test_a_month_view_reads_at_most_six_weeks(api, plan):
    async def read(start, end):
        return await api("learner", "GET", f"plans/{plan['id']}", start=start, end=end)

    six_weeks = (await read("2027-04-26", "2027-06-06")).json()
    assert (six_weeks["start"], six_weeks["end"], len(six_weeks["days"])) == ("2027-04-26", "2027-06-06", 4)
    one_day = (await read("2027-05-13", "2027-05-13")).json()
    assert [day["date"] for day in one_day["days"]] == ["2027-05-13"] and one_day["holidays"] == []
    assert one_day["course_uuids"] == six_weeks["course_uuids"] == ["course_2", "course_1"]
    assert refusal(await read("2027-04-26", "2027-06-07"))[1] == "STUDY_RANGE_INVALID"
    assert refusal(await read("2027-05-14", "2027-05-13"))[1] == "STUDY_RANGE_INVALID"


async def test_same_heading_in_two_lessons_stays_with_its_lesson(api, db, path):
    await add_lesson(db, 212, 21, "二つ目の教材", [heading("手順")])
    await db.commit()
    created = await api("admin", "POST", "groups/10/plans",
                        plan_body(entry("12", 21, sections=[(212, "section-手順")])))
    section = (await window(api, created.json()["id"]))["days"][0]["entries"][0]["sections"]
    assert [(item["activity_uuid"], item["section_id"]) for item in section] == [("activity_212", "section-手順")]


@pytest.mark.parametrize("case", SECTION_CASES, ids=lambda case: case["name"])
def test_section_ids_match_the_reader(case):
    assert [
        {"id": section_id, "title": title} for section_id, title in lessons.lesson_sections(case["document"]["content"])
    ] == case["sections"]


async def test_postgres_reads_heading_nodes_only():
    """The body is never selected; the E2E suite runs the same statement on PostgreSQL."""
    result = SimpleNamespace(all=lambda: [(1, heading("手順")), (1, heading("確認")), (2, heading("準備"))])
    session = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=postgresql.dialect()), execute=AsyncMock(return_value=result),
    )
    blocks = await lessons._blocks(session, [1, 2])
    assert {key: len(value) for key, value in blocks.items()} == {1: 2, 2: 1}
    statement, params = session.execute.await_args.args
    assert params == {"ids": [1, 2]}
    assert [name for name in statement.selected_columns.keys()] == ["activity_id", "node"]
