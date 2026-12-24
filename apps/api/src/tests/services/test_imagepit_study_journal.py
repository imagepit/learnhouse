"""IMAGEPIT: study journals. Who reads what, and until when. Through the API and the real services."""
import logging
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import delete, func, select, update

from src.db.imagepit_study import StudyComment, StudyDay, StudyJournal, StudyPlan, StudyRecord
from src.db.user_audit_events import UserAuditEvent
from src.db.usergroup_user import UserGroupUser
from src.db.users import AnonymousUser, APITokenUser, User
from src.services.admin import admin as admin_service
from src.services.imagepit_study import journals
from src.services.orgs.users import remove_user_from_org
from src.tests.services.test_imagepit_study_plan import (  # noqa: F401
    JST,
    api,
    clock,
    enforce_foreign_keys,
    entry,
    path,
    people,
    plan,
    plan_body,
    refusal,
    update_body,
)
from src.tests.services.test_imagepit_study_records import days, enrolled, visit  # noqa: F401

# The learner's day on the fixture plan, 2027-05-11, as everyone else addresses it.
LEARNER = "learners/2/plans/1/days"
READERS = ("follower", "leader", "admin")
STRANGERS = ("expired", "outsider", "poster", "organizer", "other_admin")


async def save(api, version: int = 0, day: str = "11", who: str = "learner", plan_id: int = 1, **fields):  # noqa: F811
    return await api(who, "PUT", f"plans/{plan_id}/days/2027-05-{day}/journal", {"version": version, **fields})


async def share(api, version: int = 0, day: str = "11", **fields) -> dict:  # noqa: F811
    response = await save(api, version, day, share=True, **fields)
    assert response.status_code == 200, response.text
    return response.json()


async def seen(api, who: str, **window) -> dict[str, dict]:  # noqa: F811
    """The learner's days as someone else reads them."""
    response = await api(who, "GET", LEARNER, **{"start": "2027-05-03", "end": "2027-06-13", **window})
    assert response.status_code == 200, (who, response.text)
    return {day["date"][5:]: day for day in response.json()}


async def comment(api, who: str = "follower", body: str = "明日は境界値から始めましょう", day: str = "11"):  # noqa: F811
    return await api(who, "POST", f"{LEARNER}/2027-05-{day}/comments", {"body": body})


async def count(db, table) -> int:
    return (await db.execute(select(func.count()).select_from(table))).scalar_one()


# ── writing ─────────────────────────────────────────────────────────────


async def test_a_draft_is_saved_field_by_field(api, plan):  # noqa: F811
    first = await save(api, plan="条件を整理する\n境界値も見る", consult=True)
    assert first.status_code == 200 and first.json() == {
        "version": 1, "updated_on": "2027-05-11", "shared": None, "shared_on": None, "comments": [],
        "draft": {"plan": "条件を整理する\n境界値も見る", "learned": "", "noticed": "", "tomorrow": "", "consult": True},
    }
    assert first.headers["Cache-Control"] == "private, no-store"
    second = (await save(api, 1, learned="条件の読み方", consult=False)).json()
    assert second["version"] == 2 and second["draft"] == {
        "plan": "条件を整理する\n境界値も見る", "learned": "条件の読み方", "noticed": "", "tomorrow": "", "consult": False,
    }
    assert (await days(api))["05-11"]["journal"] == second
    assert (await save(api, 2, learned="")).json()["draft"]["learned"] == ""


async def test_a_save_from_an_old_screen_is_refused(api, plan):  # noqa: F811
    await save(api, plan="1つ目の画面")
    for version in (0, 2):
        assert refusal(await save(api, version, plan="2つ目の画面")) == (409, "STUDY_JOURNAL_CHANGED", None)
    assert (await days(api))["05-11"]["journal"]["draft"]["plan"] == "1つ目の画面"


@pytest.mark.parametrize("existing", [False, True])
async def test_simultaneous_saves_are_refused(api, db, plan, monkeypatch, existing):  # noqa: F811
    """Both screens looked before either had saved."""
    if existing:
        await save(api, plan="はじめ")
    own, raced = journals._own, []

    async def other_screen_saves_first(session, user_id, plan_id, day):
        found = await own(session, user_id, plan_id, day)
        if not raced:
            raced.append(True)
            assert (await save(api, int(existing), plan="先に保存")).status_code == 200
        return found

    monkeypatch.setattr(journals, "_own", other_screen_saves_first)
    assert refusal(await save(api, int(existing), plan="後から保存")) == (409, "STUDY_JOURNAL_CHANGED", None)
    [journal] = (await db.execute(select(StudyJournal))).scalars().all()
    assert (journal.draft["plan"], journal.version) == ("先に保存", int(existing) + 1)


async def test_plans_look_ahead_and_reflections_look_back(api, plan, clock):  # noqa: F811
    assert (await save(api, day="12", plan="明日の計画")).status_code == 200
    assert (await save(api, day="10", learned="昨日の学び")).status_code == 200
    assert refusal(await save(api, 1, "12", tomorrow="早すぎる")) == (422, "STUDY_JOURNAL_CLOSED", "2027-05-12")
    assert refusal(await save(api, 1, "10", plan="遅すぎる")) == (422, "STUDY_JOURNAL_CLOSED", "2027-05-10")
    # Only a change counts: the page may send what it showed.
    assert (await save(api, 1, "10", plan="", noticed="気づき", consult=True)).status_code == 200

    # Midnight passes while the page is open. Yesterday's reflection can still be written.
    clock.now = datetime(2027, 5, 12, 0, 1, tzinfo=JST)
    assert refusal(await save(api, plan="書きかけ")) == (422, "STUDY_JOURNAL_CLOSED", "2027-05-11")
    late = (await save(api, learned="翌日に書いた")).json()
    assert late["updated_on"] == "2027-05-12"


async def test_days_of_the_plan_include_the_ones_between_study_days(api, plan, clock):  # noqa: F811
    changed = await api("admin", "PUT", "plans/1", update_body(1, entry("17", 22)))
    assert changed.status_code == 200
    for day, status in {"09": 422, "10": 200, "15": 200, "17": 200, "18": 422}.items():
        fields = {"plan": "計画"} if day > "11" else {"learned": "学び"}
        assert (await save(api, day=day, **fields)).status_code == status, day
    assert refusal(await save(api, day="18", plan="計画")) == (422, "STUDY_JOURNAL_OUTSIDE", "2027-05-18")


async def test_input_limits(api, plan):  # noqa: F811
    assert (await save(api, plan="あ" * 4000)).status_code == 200
    assert (await save(api, 1, noticed="あ" * 4001)).status_code == 422
    await share(api, 1)
    for body in ("", " \n ", "あ" * 4001):
        assert (await comment(api, body=body)).status_code == 422
    assert (await comment(api, body=" よい計画です ")).json()[0]["body"] == "よい計画です"


async def test_only_current_members_write(api, plan):  # noqa: F811
    for who in ("expired", "outsider", "follower", "admin", "other_admin"):
        assert (await save(api, who=who, plan="x")).status_code == 403, who
    assert (await save(api, who=AnonymousUser(), plan="x")).status_code == 401
    assert (await save(api, who=APITokenUser(org_id=1), plan="x")).status_code == 403
    assert (await save(api, plan_id=999, plan="x")).status_code == 404


async def test_the_next_study_day_starts_from_the_last_aim(api, plan, clock):  # noqa: F811
    await share(api, day="10", tomorrow="境界値を試す")
    await save(api, 1, "10", tomorrow="境界値を3つ試す")
    aim = {"date": "2027-05-10", "text": "境界値を3つ試す"}
    assert (await days(api))["05-11"]["carried"] == aim
    # A window that starts later still knows the study day before it.
    assert (await days(api, start="2027-05-11"))["05-11"]["carried"] == aim
    assert "05-12" not in await days(api)
    # Others see the aim that was shared.
    assert (await seen(api, "follower"))["05-11"]["carried"]["text"] == "境界値を試す"
    await save(api, 2, "10", tomorrow=" ")
    assert "05-11" not in await days(api)


# ── drafts stay with the learner ────────────────────────────────────────


async def test_others_never_learn_of_a_draft(api, enrolled):  # noqa: F811
    await visit(api)
    before = {who: (await seen(api, who), (await api(who, "GET", "learners/2/plans", org_id=1)).json()) for who in READERS}
    await save(api, plan="まだ見せない計画", consult=True)
    await save(api, day="12", plan="明日の下書き")
    await save(api, day="10", tomorrow="下書きの抱負")
    for who in READERS:
        response = await api(who, "GET", LEARNER, start="2027-05-03", end="2027-06-13")
        assert (await seen(api, who), (await api(who, "GET", "learners/2/plans", org_id=1)).json()) == before[who]
        assert "draft" not in response.text and "下書き" not in response.text and "見せない" not in response.text
        assert (await comment(api, who)).status_code == (await comment(api, who, day="13")).status_code == 404
        assert (await comment(api, who)).json() == (await comment(api, who, day="13")).json()


async def test_edits_after_sharing_wait_for_the_next_share(api, plan):  # noqa: F811
    shared = await share(api, plan="共有した計画", learned="共有した学び", consult=True)
    assert shared["shared"] == shared["draft"] and shared["shared_on"] == "2027-05-11"
    rewritten = (await save(api, 1, learned="書き直した学び")).json()
    assert rewritten["shared"]["learned"] == "共有した学び"
    for who in READERS:
        journal = (await seen(api, who))["05-11"]["journal"]
        assert journal == {"shared": shared["shared"], "shared_on": "2027-05-11", "comments": []}
    await share(api, 2)
    assert (await seen(api, "admin"))["05-11"]["journal"]["shared"]["learned"] == "書き直した学び"


async def test_only_those_who_follow_the_learner_read(api, plan):  # noqa: F811
    await share(api, learned="学び")
    window = {"start": "2027-05-10", "end": "2027-05-14"}
    # The learner has their own route.
    for who in (*STRANGERS, "learner"):
        assert (await api(who, "GET", LEARNER, **window)).status_code == 403, who
        assert (await api(who, "GET", "learners/2/plans", org_id=1)).status_code == 403, who
        assert (await comment(api, who)).status_code == 403, who
    for who, status in ((AnonymousUser(), 401), (APITokenUser(org_id=1), 403)):
        assert (await api(who, "GET", LEARNER, **window)).status_code == status
        assert (await comment(api, who)).status_code == status
    for who in ("expired", "outsider", "admin"):
        assert (await api(who, "GET", "plans/1/days", **window)).status_code == 404, who
    # Learners who are not on this plan, or not in the organization.
    assert (await api("follower", "GET", "learners/4/plans", org_id=1)).status_code == 403
    assert (await api("admin", "GET", "learners/20/plans", org_id=1)).status_code == 404
    assert (await api("admin", "GET", "learners/2/plans/999/days", **window)).status_code == 404
    for url in (LEARNER, "plans/1/days"):
        who = "admin" if url == LEARNER else "learner"
        assert refusal(await api(who, "GET", url, start="2027-05-01", end="2027-06-12"))[1] == "STUDY_RANGE_INVALID"


async def test_a_manager_sees_only_the_plans_of_their_groups(api, db, plan):  # noqa: F811
    db.add(UserGroupUser(usergroup_id=11, user_id=2, org_id=1))
    await db.commit()
    other = await api("admin", "POST", "groups/11/plans", plan_body(entry("18", 21), name="別の日程"))
    assert other.status_code == 201
    listed = {
        who: [(item["id"], item["closed"], item["edit_group_id"]) for item in
              (await api(who, "GET", "learners/2/plans", org_id=1)).json()]
        for who in READERS
    }
    # Only the leader and the admin may change a schedule.
    assert listed == {
        "follower": [(1, False, None)], "leader": [(1, False, 10)], "admin": [(1, False, 10), (2, False, 11)],
    }
    window = {"start": "2027-05-10", "end": "2027-05-14"}
    assert (await api("follower", "GET", "learners/2/plans/2/days", **window)).status_code == 403
    assert (await api("admin", "GET", "learners/2/plans/2/days", **window)).status_code == 200


# ── taking it back, leaving the group ───────────────────────────────────


async def test_unsharing_hides_the_text_and_the_comments(api, plan):  # noqa: F811
    await share(api, learned="学び")
    await comment(api)
    back = await api("learner", "DELETE", "plans/1/days/2027-05-11/share")
    assert back.status_code == 200
    # The page may keep saving from here: unsharing changes no text.
    assert (back.json()["version"], back.json()["shared"], len(back.json()["comments"])) == (1, None, 1)
    for who in READERS:
        assert await seen(api, who) == {}
        assert (await comment(api, who)).status_code == 404
    await share(api, 1)
    assert len((await seen(api, "follower"))["05-11"]["journal"]["comments"]) == 1
    assert (await api("learner", "DELETE", "plans/1/days/2027-05-12/share")).status_code == 404
    assert (await api("outsider", "DELETE", "plans/1/days/2027-05-11/share")).status_code == 404


@pytest.mark.parametrize("ended", ["expired", "removed"])
async def test_after_the_group_only_the_learner_and_admins_read(api, db, plan, ended):  # noqa: F811
    await share(api, learned="学び")
    await save(api, day="10", learned="下書きのまま")
    membership = (UserGroupUser.user_id == 2, UserGroupUser.usergroup_id == 10)
    if ended == "expired":
        past = datetime.now(timezone.utc) - timedelta(minutes=1)
        await db.execute(update(UserGroupUser).where(*membership).values(expires_at=past))
    else:
        await db.execute(delete(UserGroupUser).where(*membership))
    await db.commit()

    window = {"start": "2027-05-10", "end": "2027-05-14"}
    for who in ("follower", "leader"):
        assert (await api(who, "GET", LEARNER, **window)).status_code == 403
        assert (await api(who, "GET", "learners/2/plans", org_id=1)).status_code == 403
        assert (await comment(api, who)).status_code == 403
    assert list(await seen(api, "admin")) == ["05-11"]
    [listed] = (await api("admin", "GET", "learners/2/plans", org_id=1)).json()
    assert (listed["id"], listed["closed"], listed["last_date"]) == (1, False, "2027-05-13")

    # The learner reads on, without the schedule, and can still take it back.
    [mine] = (await api("learner", "GET", "plans", org_id=1)).json()
    assert mine == {
        "id": 1, "name": "2027年度 新卒研修", "first_date": "2027-05-10", "last_date": "2027-05-11",
        "today": "2027-05-11", "closed": True, "edit_group_id": None,
    }
    assert list(await days(api)) == ["05-10", "05-11"]
    assert (await api("learner", "GET", "plans/1", **window)).status_code == 403
    assert (await save(api, 1, learned="続き")).status_code == 403
    assert (await api("learner", "DELETE", "plans/1/days/2027-05-11/share")).status_code == 200
    assert (await api("admin", "GET", "learners/2/plans", org_id=1)).json() == []


async def test_records_outlive_the_plan(api, db, engine, plan):  # noqa: F811
    await enforce_foreign_keys(db, engine)
    await share(api, learned="学び")
    await save(api, day="10", learned="下書きのまま")
    await comment(api)
    await db.execute(delete(StudyDay))
    await db.execute(delete(StudyPlan))
    await db.commit()

    [mine] = (await api("learner", "GET", "plans", org_id=1)).json()
    assert (mine["closed"], mine["first_date"], mine["last_date"]) == (True, "2027-05-10", "2027-05-11")
    body = await days(api)
    assert list(body) == ["05-10", "05-11"] and len(body["05-11"]["journal"]["comments"]) == 1
    # The dates admins get do not hint at the draft either.
    [listed] = (await api("admin", "GET", "learners/2/plans", org_id=1)).json()
    assert (listed["closed"], listed["first_date"], listed["last_date"]) == (True, "2027-05-11", "2027-05-11")
    assert list(await seen(api, "admin")) == ["05-11"]
    assert (await comment(api, "admin")).status_code == 201
    window = {"start": "2027-05-10", "end": "2027-05-14"}
    assert (await api("follower", "GET", LEARNER, **window)).status_code == 403
    assert (await api("follower", "GET", "learners/2/plans", org_id=1)).json() == []
    assert (await save(api, 1, learned="続き")).status_code == 404


# ── comments ────────────────────────────────────────────────────────────


async def test_everyone_reads_the_same_comments(api, plan):  # noqa: F811
    await share(api, learned="学び")
    first = await comment(api)
    assert first.status_code == 201
    assert len((await comment(api, "admin", "管理者より")).json()) == 2
    texts = {"明日は境界値から始めましょう", "管理者より"}
    for who, mine in {"follower": [True, False], "admin": [False, True], "leader": [False, False]}.items():
        comments = (await seen(api, who))["05-11"]["journal"]["comments"]
        assert {item["body"] for item in comments} == texts and [item["mine"] for item in comments] == mine
    own = (await days(api))["05-11"]["journal"]["comments"]
    assert [(item["body"], item["mine"]) for item in own] == [("明日は境界値から始めましょう", False), ("管理者より", False)]
    assert own[0]["author_name"] and own[0]["created_at"].endswith(("Z", "+00:00"))

    [mine, _] = own
    for who in ("admin", "leader", "learner"):
        assert (await api(who, "DELETE", f"comments/{mine['id']}")).status_code == 404
    assert (await api("follower", "DELETE", f"comments/{mine['id']}")).status_code == 204
    assert [item["body"] for item in (await days(api))["05-11"]["journal"]["comments"]] == ["管理者より"]


async def test_comments_outlive_their_author(api, db, engine, plan):  # noqa: F811
    await enforce_foreign_keys(db, engine)
    await share(api, learned="学び")
    await comment(api)
    await db.execute(delete(User).where(User.id == 6))
    await db.commit()
    [left] = (await days(api))["05-11"]["journal"]["comments"]
    assert (left["author_name"], left["mine"]) == ("", False)


# ── leaving the organization ────────────────────────────────────────────


async def _written(api, db) -> None:  # noqa: F811
    """The learner has everything there is; the poster has a journal the learner commented on."""
    await visit(api)
    await share(api, learned="学び")
    await comment(api)
    db.add(StudyJournal(id=50, org_id=1, user_id=5, plan_id=1, plan_ref=1, plan_name="日程", version=1,
                        study_date=date(2027, 5, 11), draft={}, updated_at=datetime.now(timezone.utc)))
    db.add(StudyComment(journal_id=50, author_id=2, body="ほかの人へ", created_at=datetime.now(timezone.utc)))
    await db.commit()
    assert (await count(db, StudyRecord), await count(db, StudyJournal), await count(db, StudyComment)) == (1, 2, 2)


async def _only_the_poster_is_left(db) -> None:
    db.expire_all()
    assert await count(db, StudyRecord) == 0
    assert (await db.execute(select(StudyJournal.user_id))).scalars().all() == [5]
    assert (await db.execute(select(StudyComment.body))).scalars().all() == ["ほかの人へ"]


async def test_leaving_the_organization_deletes_what_was_written(api, db, enrolled, people, mock_request):  # noqa: F811
    await _written(api, db)
    await remove_user_from_org(mock_request, 1, 2, db, people["admin"])
    await _only_the_poster_is_left(db)


@pytest.mark.parametrize("operation", ["remove_user_from_org_admin", "anonymize_user"])
async def test_the_admin_api_deletes_what_was_written(api, db, enrolled, operation):  # noqa: F811
    await _written(api, db)
    token = APITokenUser(org_id=1, created_by_user_id=1, rights={"users": {"action_delete": True}})
    await getattr(admin_service, operation)(token, 2, db)
    await _only_the_poster_is_left(db)


async def test_purging_is_limited_to_one_organization(api, db, enrolled):  # noqa: F811
    await _written(api, db)
    await journals.purge_member_study(db, 1, [])
    await journals.purge_member_study(db, 2, [2])
    assert (await count(db, StudyRecord), await count(db, StudyJournal), await count(db, StudyComment)) == (1, 2, 2)


# ── the text stays out of logs ──────────────────────────────────────────


async def test_texts_stay_out_of_logs_and_the_audit_trail(api, db, plan, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    secret = "だれにも見せない文章"
    await share(api, learned=secret)
    await comment(api, body=secret)
    await db.execute(delete(StudyComment))
    await db.commit()
    for event in (await db.execute(select(UserAuditEvent))).scalars():
        assert secret not in str(event.audit_metadata)
    app_log = [record for record in caplog.records if not record.name.startswith(("aiosqlite", "sqlalchemy"))]
    assert not any(secret in record.getMessage() for record in app_log)


@pytest.mark.parametrize("version", [0, 1])
async def test_a_failing_database_does_not_print_the_text(api, db, plan, version):  # noqa: F811
    if version:
        await save(api, plan="はじめ")
    await db.execute(text(
        "CREATE TRIGGER refuse BEFORE {} ON imagepit_study_journal BEGIN SELECT 1 FROM missing; END"
        .format("UPDATE" if version else "INSERT")
    ))
    await db.commit()
    with pytest.raises(OperationalError) as failure:
        await save(api, version, plan="だれにも見せない文章")
    assert "だれにも" not in str(failure.value)
