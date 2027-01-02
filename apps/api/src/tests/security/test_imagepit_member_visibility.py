"""Two client companies in one organization must not see each other (IMAGEPIT).

Each company has its own user group. A learner finds themself, the current
members of their groups and the staff; a group's manager also finds the people
of the groups they manage; staff and API tokens find everyone. Every route
that answers with a name or a group name is tried as each of those people.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from src.core.events.database import get_db_session
from src.db.resource_authors import ResourceAuthor, ResourceAuthorshipEnum, ResourceAuthorshipStatusEnum
from src.db.roles import Role, RoleTypeEnum
from src.db.trail_runs import TrailRun
from src.db.trails import Trail
from src.db.user_organizations import UserOrganization
from src.db.usergroup_extras import UserGroupManager
from src.db.usergroup_resources import UserGroupResource
from src.db.usergroup_user import UserGroupUser
from src.db.usergroups import UserGroup
from src.db.users import APITokenUser, PublicUser, User
from src.routers.messaging.messaging import router as messaging_router
from src.security.api_token_utils import get_authenticated_non_api_token_user
from src.services.messaging import messaging as msg
from src.services.messaging import realtime
from src.services.search.search import search_across_org
from src.services.usergroups import space
from src.services.users.usergroups import (
    get_usergroups_by_resource,
    read_usergroup_by_id,
    read_usergroups_by_org_id,
)
from src.services.users.users import read_user_by_id, read_user_by_username, read_user_by_uuid
from src.tests.conftest import USER_RIGHTS
from src.tests.services.test_messaging_realtime import FakeAsyncRedis

NOW = str(datetime.now())
GROUP_A, GROUP_B, GROUP_A_TEAM, GROUP_ELSEWHERE = 10, 11, 12, 13

# username: (id, role in the organization)
PEOPLE = {
    "admin": (1, 1), "teacher": (20, 3),
    "a_one": (31, 4), "a_two": (32, 4), "a_team": (33, 4), "a_expired": (34, 4), "a_manager": (35, 4),
    "b_one": (41, 4), "b_two": (42, 4),
    "both": (51, 4), "alone": (52, 4), "teaches_elsewhere": (53, 4),
}
STAFF = {"admin", "teacher"}
EVERYONE = set(PEOPLE)
# Who each person sees, themself included.
SEES = {
    "admin": EVERYONE,
    "teacher": EVERYONE,
    "a_one": STAFF | {"a_one", "a_two", "both"},
    "a_expired": STAFF | {"a_expired"},
    "a_manager": STAFF | {"a_manager", "a_one", "a_two", "both", "a_team"},
    "b_one": STAFF | {"b_one", "b_two", "both", "teaches_elsewhere"},
    "both": STAFF | {"a_one", "a_two", "both", "b_one", "b_two", "teaches_elsewhere"},
    "alone": STAFF | {"alone"},
    # Instructor in another organization, learner of company B here.
    "teaches_elsewhere": STAFF | {"b_one", "b_two", "both", "teaches_elsewhere"},
}
SEES_GROUPS = {
    "admin": {GROUP_A, GROUP_B, GROUP_A_TEAM},
    "teacher": {GROUP_A, GROUP_B, GROUP_A_TEAM},
    "a_one": {GROUP_A},
    "a_expired": set(),
    "a_manager": {GROUP_A, GROUP_A_TEAM},
    "b_one": {GROUP_B},
    "both": {GROUP_A, GROUP_B},
    "alone": set(),
    "teaches_elsewhere": {GROUP_B},
}
viewers = pytest.mark.parametrize("viewer", sorted(SEES))


@pytest.fixture(autouse=True)
def quiet():
    """Messaging is EE-only self-hosted; policies and Redis are not under test."""
    with patch("src.security.features_utils.resolve.get_deployment_mode", return_value="ee"), \
         patch("src.services.messaging.messaging.enforce_org_mfa", new=AsyncMock()), \
         patch("src.services.security.rate_limiting.check_rate_limit", return_value=(True, 0, 0)), \
         patch("src.services.search.search.search_courses", new_callable=AsyncMock, return_value=[]):
        yield


def account(uid: int, username: str, first_name: str = "") -> User:
    return User(
        id=uid, username=username, first_name=first_name or username.title(), last_name="Sample",
        email=f"{username}@example.com", password="x", user_uuid=f"user_{username}",
        creation_date=NOW, update_date=NOW,
    )


def belongs(user_id: int, org_id: int, role_id: int) -> UserOrganization:
    return UserOrganization(user_id=user_id, org_id=org_id, role_id=role_id, creation_date=NOW, update_date=NOW)


@pytest.fixture
async def people(db, org, other_org, admin_role, user_role) -> dict[str, PublicUser]:
    rights = USER_RIGHTS.model_dump()
    rights["dashboard"]["action_access"] = True
    db.add(Role(id=3, name="Instructor", org_id=None, role_type=RoleTypeEnum.TYPE_GLOBAL,
                role_uuid="role_instructor", rights=rights, creation_date=NOW, update_date=NOW))
    out = {}
    for username, (uid, role_id) in PEOPLE.items():
        user = account(uid, username)
        db.add(user)
        db.add(belongs(uid, org.id, role_id))
        out[username] = PublicUser(id=uid, username=username, first_name=user.first_name, last_name="Sample",
                                   email=user.email, user_uuid=user.user_uuid)
    db.add(belongs(PEOPLE["teaches_elsewhere"][0], other_org.id, 3))
    for gid, name, org_id, parent in (
        (GROUP_A, "Company A", org.id, None), (GROUP_B, "Company B", org.id, None),
        (GROUP_A_TEAM, "Company A team", org.id, GROUP_A), (GROUP_ELSEWHERE, "Elsewhere", other_org.id, None),
    ):
        db.add(UserGroup(id=gid, name=name, description="", org_id=org_id, usergroup_uuid=f"usergroup_{gid}",
                         parent_id=parent, settings={"space_enabled": True}, creation_date=NOW, update_date=NOW))
    ended = datetime.now(timezone.utc) - timedelta(days=1)
    later = datetime.now(timezone.utc) + timedelta(days=30)
    for username, gid, expires_at in (
        ("a_one", GROUP_A, None), ("a_two", GROUP_A, later), ("a_expired", GROUP_A, ended), ("both", GROUP_A, None),
        ("a_team", GROUP_A_TEAM, None),
        ("b_one", GROUP_B, None), ("b_two", GROUP_B, None), ("both", GROUP_B, None), ("teaches_elsewhere", GROUP_B, None),
    ):
        db.add(UserGroupUser(usergroup_id=gid, user_id=PEOPLE[username][0], org_id=org.id, expires_at=expires_at))
    db.add(UserGroupManager(usergroup_id=GROUP_A, user_id=PEOPLE["a_manager"][0], org_id=org.id))
    await db.commit()
    return out


def token(org_id: int = 1) -> APITokenUser:
    # Its id is also a learner's: a token must never be read as that person.
    read = {"action_create": False, "action_read": True, "action_update": False, "action_delete": False}
    return APITokenUser(id=PEOPLE["alone"][0], org_id=org_id, token_name="t", created_by_user_id=1,
                        rights={bucket: read for bucket in ("search", "users", "usergroups")})


async def refused(call) -> int:
    with pytest.raises(HTTPException) as error:
        await call
    return error.value.status_code


# ── people ──────────────────────────────────────────────────────────────


@viewers
async def test_search_finds_only_visible_people(db, org, people, mock_request, viewer):
    found = await search_across_org(mock_request, people[viewer], org.slug, "Sample", db, limit=50)
    assert {u.username for u in found.users} == SEES[viewer]
    assert found.total_users == len(SEES[viewer])


async def test_demo_search_also_respects_company_groups(db, org, people, mock_request):
    from src.services.demo.flags import DEMO_SIGNUP_METHOD

    org.is_demo = True
    for name in ("a_two", "b_one"):
        (await db.get(User, people[name].id)).signup_method = DEMO_SIGNUP_METHOD
    await db.commit()
    found = await search_across_org(mock_request, people["a_one"], org.slug, "Sample", db, limit=50)
    assert {u.username for u in found.users} == {"a_one", "a_two"}
    assert found.total_users == 2


async def test_search_with_a_token_is_unchanged(db, org, people, mock_request):
    found = await search_across_org(mock_request, token(), org.slug, "Sample", db, limit=50)
    assert {u.username for u in found.users} == EVERYONE


@viewers
async def test_user_lookups_answer_404_for_the_others(db, people, mock_request, viewer):
    me = people[viewer]
    for username, target in people.items():
        for lookup, key in ((read_user_by_id, target.id), (read_user_by_uuid, target.user_uuid),
                            (read_user_by_username, target.username)):
            if username in SEES[viewer]:
                assert (await lookup(mock_request, db, me, key)).username == username
            else:
                assert await refused(lookup(mock_request, db, me, key)) == 404


@viewers
async def test_message_directory_and_presence(db, org, people, viewer):
    me = people[viewer]
    ids = [u.id for u in people.values()]
    names = {u.id: name for name, u in people.items()}
    assert {p["username"] for p in await msg.directory(org.id, "", me, db, limit=100)} == SEES[viewer] - {viewer}
    assert {p["username"] for p in await msg.directory(org.id, "Sample", me, db, limit=100)} == SEES[viewer] - {viewer}
    assert {names[p["user_id"]] for p in await msg.presence_for(org.id, ids, me, db)} == SEES[viewer]


async def test_directory_filters_before_its_limit(db, org, people):
    """The directory reads 400 rows by name; colleagues must not be cut off by
    hundreds of people the learner cannot see."""
    for i in range(401):
        db.add(account(1000 + i, f"crowd{i}", first_name=f"AAA{i:03}"))
        db.add(belongs(1000 + i, org.id, 4))
        db.add(UserGroupUser(usergroup_id=GROUP_B, user_id=1000 + i, org_id=org.id))
    await db.commit()
    found = await msg.directory(org.id, "", people["a_one"], db, limit=100)
    assert {p["username"] for p in found} == SEES["a_one"] - {"a_one"}


@viewers
async def test_conversations_start_only_with_visible_people(db, org, people, viewer):
    me = people[viewer]
    group = await msg.create_conversation(
        msg.ConversationCreate(org_id=org.id, kind="group", user_uuids=[people["admin" if viewer != "admin" else "teacher"].user_uuid]), me, db)
    for username, target in people.items():
        if username == viewer:
            continue
        dm = msg.ConversationCreate(org_id=org.id, kind="dm", user_uuids=[target.user_uuid])
        added = msg.MembersAdd(user_uuids=[target.user_uuid])
        if username in SEES[viewer]:
            assert (await msg.create_conversation(dm, me, db))["member_count"] == 2
            await msg.add_members(group["conversation_uuid"], added, me, db)
        else:
            assert await refused(msg.create_conversation(dm, me, db)) == 404
            assert await refused(msg.add_members(group["conversation_uuid"], added, me, db)) == 404


async def test_people_invited_by_staff_stay_listed(db, org, people):
    """A chat staff open across companies names its members, as before."""
    conv = await msg.create_conversation(msg.ConversationCreate(
        org_id=org.id, kind="group", user_uuids=[people["a_one"].user_uuid, people["b_one"].user_uuid]), people["admin"], db)
    seen = await msg.get_conversation(conv["conversation_uuid"], people["a_one"], db)
    assert {m["username"] for m in seen["members"]} == {"admin", "a_one", "b_one"}


# ── announcements ───────────────────────────────────────────────────────


@pytest.fixture
async def announced(db, org, course, people):
    """An announcement to the whole organization and one to a course both
    companies take. Returns the two conversation uuids."""
    for username, person in people.items():
        if username in STAFF:
            continue
        trail = Trail(org_id=org.id, user_id=person.id, trail_uuid=f"trail_{username}", creation_date=NOW, update_date=NOW)
        db.add(trail)
        await db.flush()
        db.add(TrailRun(trail_id=trail.id, course_id=course.id, org_id=org.id, user_id=person.id,
                        creation_date=NOW, update_date=NOW))
    db.add(ResourceAuthor(resource_uuid=course.course_uuid, user_id=people["teacher"].id,
                          authorship=ResourceAuthorshipEnum.CREATOR,
                          authorship_status=ResourceAuthorshipStatusEnum.ACTIVE))
    await db.commit()
    everyone = await msg.send_broadcast(msg.BroadcastCreate(org_id=org.id, content="hello"), people["admin"], db)
    in_course = await msg.send_broadcast(
        msg.BroadcastCreate(org_id=org.id, course_uuid=course.course_uuid, content="hello"), people["teacher"], db)
    return [c["conversation"]["conversation_uuid"] for c in (everyone, in_course)]


@viewers
async def test_announcements_list_only_visible_members(db, org, people, announced, viewer):
    me = people[viewer]
    whole, in_course = announced
    listed = {c["conversation_uuid"]: c for c in await msg.list_conversations(org.id, me.id, db)}
    for conversation_uuid, members in ((whole, EVERYONE), (in_course, EVERYONE - {"admin"})):
        if viewer not in members:
            continue
        opened = await msg.get_conversation(conversation_uuid, me, db)
        for conv in (opened, listed[conversation_uuid]):
            assert {m["username"] for m in conv["members"]} == SEES[viewer] & members
            # The number of recipients stays the real one.
            assert conv["member_count"] == len(members)


async def test_company_visibility_and_blocks_apply_together(db, org, people, announced):
    from src.db.moderation import UserBlock

    me, colleague, outsider = people["a_one"], people["a_two"], people["b_one"]

    async def start(kind, target):
        return await msg.create_conversation(
            msg.ConversationCreate(org_id=org.id, kind=kind, user_uuids=[target.user_uuid]), me, db,
        )

    dm = await start("dm", colleague)
    group = await start("group", colleague)
    uuid = group["conversation_uuid"]
    await msg.add_members(uuid, msg.MembersAdd(user_uuids=[people["teacher"].user_uuid]), me, db)
    await msg.send_message(uuid, msg.MessageCreate(content="lesson one"), people["teacher"], db)
    await msg.send_message(uuid, msg.MessageCreate(content="lesson two"), colleague, db)
    db.add(UserBlock(blocker_user_id=me.id, blocked_user_id=colleague.id, creation_date=NOW))
    await db.commit()

    listed = {c["conversation_uuid"]: c for c in await msg.list_conversations(org.id, me.id, db)}
    assert {u["username"] for u in listed[announced[0]]["members"]} == SEES["a_one"]
    assert listed[uuid]["last_message"]["content"] == "lesson one"
    assert listed[uuid]["unread_count"] == 1
    assert (await msg.unread_total(org.id, me, db))["unread"] == sum(c["unread_count"] for c in listed.values())
    history = (await msg.list_messages(uuid, me, db))["messages"]
    assert [m["content"] for m in history if m["content"].startswith("lesson")] == ["lesson one"]
    assert [m["content"] for m in await msg.search_messages(org.id, "lesson", me, db)] == ["lesson one"]

    with patch.object(realtime, "publish_to_users") as publish:
        await msg.set_typing(announced[0], msg.TypingUpdate(), me, db)
        assert await refused(msg.set_typing(dm["conversation_uuid"], msg.TypingUpdate(), me, db)) == 403
        publish.assert_not_called()
        await msg.set_typing(uuid, msg.TypingUpdate(), colleague, db)
        assert me.id not in publish.call_args.args[1]
        assert people["teacher"].id in publish.call_args.args[1]

    assert {p["username"] for p in await msg.directory(org.id, "", me, db)} == STAFF | {"both"}
    another = await start("group", people["teacher"])
    for target, status in ((outsider, 404), (colleague, 403)):
        assert await refused(start("dm", target)) == status
        assert await refused(start("group", target)) == status
        add = msg.MembersAdd(user_uuids=[target.user_uuid])
        assert await refused(msg.add_members(another["conversation_uuid"], add, me, db)) == status

    ids = [person.id for person in people.values()]
    expected = {people[name].id for name in SEES["a_one"] - {"a_two"}}
    for viewer in (me, colleague):
        visible = await msg.visible_presence_ids(db, viewer.id, org.id)
        allowed = (expected - {me.id}) | {viewer.id}
        assert {p["user_id"] for p in await msg.presence_for(org.id, ids, viewer, db)} == allowed
        events = await stream(viewer.id, {"type": "hello"}, visible, set(ids))
        assert set(events[0]["online_user_ids"]) == allowed
        assert {e["user_id"] for e in events if e["type"] == "presence"} == allowed - {viewer.id}


async def test_leaving_or_typing_in_an_announcement_names_nobody(db, people, announced):
    for conversation_uuid in announced:
        with patch.object(realtime, "publish_to_users") as publish:
            await msg.set_typing(conversation_uuid, msg.TypingUpdate(), people["b_one"], db)
            publish.assert_not_called()
            await msg.set_typing(conversation_uuid, msg.TypingUpdate(), people["teacher"], db)
        assert publish.called == (conversation_uuid == announced[1])  # only the course team can post there
        await msg.leave_conversation(conversation_uuid, people["b_one"], db)
        page = await msg.list_messages(conversation_uuid, people["a_one"], db)
        assert [m["kind"] for m in page["messages"]] == ["announcement"]


# ── live presence ───────────────────────────────────────────────────────


async def stream(user_id: int, hello: dict, visible_ids, online: set[int]) -> list[dict]:
    """The events one open stream delivers while everyone comes online."""
    events = [{"type": "presence", "user_id": uid, "online": True} for uid, _ in PEOPLE.values()]
    events.append({"type": "message.new"})
    fake = FakeAsyncRedis([{"type": "message", "data": json.dumps(e)} for e in events])
    polls = iter([False] * len(events))

    async def nothing(*_):
        return None

    async def is_disconnected():
        return next(polls, True)

    with patch.object(realtime, "get_async_redis", return_value=fake), \
         patch.object(realtime, "online_user_ids", return_value=online):
        chunks = [c async for c in realtime.event_stream(
            1, user_id, hello, nothing, nothing, is_disconnected, visible_ids=visible_ids)]
    return [json.loads(c.removeprefix("data: ")) for c in chunks if c.startswith("data: ")]


@viewers
async def test_stream_delivers_presence_of_visible_people(db, org, people, viewer):
    me = people[viewer]
    ids = {uid: name for name, (uid, _) in PEOPLE.items()}
    opened = {}

    def fake_stream(org_id, user_id, hello, presence_payload, on_offline, is_disconnected, visible_ids):
        opened.update(hello=hello, visible_ids=visible_ids)

        async def empty():
            yield "data: ok\n\n"
        return empty()

    app = FastAPI()
    app.include_router(messaging_router, prefix="/messaging")
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_authenticated_non_api_token_user] = lambda: me
    with patch.object(realtime, "event_stream", fake_stream), \
         patch.object(realtime, "online_user_ids", return_value=set(ids)):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/messaging/stream", params={"org_id": org.id})).status_code == 200
    assert {ids[i] for i in opened["hello"]["online_user_ids"]} == SEES[viewer]

    for hello in (opened["hello"], {"type": "hello"}):
        events = await stream(me.id, hello, opened["visible_ids"], online=set(ids))
        assert {ids[i] for i in events[0]["online_user_ids"]} == SEES[viewer]
        assert {ids[e["user_id"]] for e in events[1:] if e["type"] == "presence"} == SEES[viewer] - {viewer}
        assert events[-1] == {"type": "message.new"}


# ── groups ──────────────────────────────────────────────────────────────


@viewers
async def test_group_names_stay_within_the_company(db, org, course, people, mock_request, viewer):
    me = people[viewer]
    for gid in (GROUP_A, GROUP_B, GROUP_A_TEAM):
        db.add(UserGroupResource(usergroup_id=gid, resource_uuid=course.course_uuid, org_id=org.id))
    await db.commit()
    assert {g.id for g in await read_usergroups_by_org_id(mock_request, db, me, org.id)} == SEES_GROUPS[viewer]
    assert {g.id for g in await get_usergroups_by_resource(mock_request, db, me, course.course_uuid)} == SEES_GROUPS[viewer]
    for gid in (GROUP_A, GROUP_B, GROUP_A_TEAM):
        if gid in SEES_GROUPS[viewer]:
            assert (await read_usergroup_by_id(mock_request, db, me, gid)).id == gid
        else:
            assert await refused(read_usergroup_by_id(mock_request, db, me, gid)) == 404


async def test_group_names_with_a_token_are_unchanged(db, org, people, mock_request):
    with patch("src.services.users.usergroups.require_org_membership", new=AsyncMock()):
        groups = await read_usergroups_by_org_id(mock_request, db, token(), org.id)
    assert {g.id for g in groups} == {GROUP_A, GROUP_B, GROUP_A_TEAM}
    assert (await read_usergroup_by_id(mock_request, db, token(), GROUP_B)).name == "Company B"


async def test_group_space_follows_current_membership(db, org, people):
    opened = await space.space(None, db, people["a_one"], org.id, str(GROUP_A))
    assert {m["username"] for m in opened["members"]} == {"a_one", "a_two", "both"}
    assert opened["member_count"] == 3
    for outsider in ("a_expired", "b_one", "alone"):
        assert await refused(space.space(None, db, people[outsider], org.id, str(GROUP_A))) == 404
    assert (await space.space(None, db, people["a_manager"], org.id, str(GROUP_A)))["preview"]
