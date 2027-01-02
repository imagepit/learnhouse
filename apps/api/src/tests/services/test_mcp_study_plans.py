"""MCPの実際の権限検査と承認を通し、学習運営サービスとの通信だけを置き換える。"""

import json
import logging
from functools import partial

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.users import APITokenUser
from src.security.auth import decode_jwt
from src.security.mcp_auth import MCPPrincipal
from src.services.ai.tools import get_mcp_registry, get_registry
from src.services.mcp import approvals, handlers
from src.tests.services.test_mcp_approvals import FakeRedis, call, ctx_for
from src.tests.services.test_usergroups_v2_core import mkgroup

GROUP = {"usergroup_uuid": "usergroup_10"}
PLAN = {**GROUP, "plan_id": 7}
DRAFT = {**GROUP, "path_uuid": "path_test", "start_date": "2027-01-01"}
ENTRY = {"course_uuid": "course_test", "chapter_uuid": "chapter_test", "theme": "非公開の本文"}
SCHEDULE = {
    "entries": [
        {**ENTRY, "date": "2027-02-12"},
        {**ENTRY, "date": "2027-01-01"},
        {**ENTRY, "date": "2027-01-01", "chapter_uuid": "chapter_second"},
    ],
    "holidays": [{"date": "2027-01-02"}],
}
REGISTER = {**GROUP, "path_uuid": "path_test", "name": "研修", "schedule": SCHEDULE}
UPDATE = {**PLAN, "name": "研修", "schedule": SCHEDULE, "today": "2026-12-31", "version": 2}
CALLS = {
    "list_study_plans": GROUP,
    "get_study_plan": PLAN,
    "draft_study_plan": DRAFT,
    "register_study_plan": REGISTER,
    "update_study_plan": UPDATE,
}
SUMMARY = {"id": 7, "first_date": "2027-01-01", "last_date": "2027-02-12", "version": 3, "today": "2027-01-01"}


@pytest.fixture
async def mcp(db, engine, org, regular_user, monkeypatch):
    await mkgroup(db, 10, "実習班")
    await mkgroup(db, 11, "別班")
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(handlers, "_async_session_factory", sessions)
    monkeypatch.setattr(handlers, "_rate_limited", lambda _: False)
    store = FakeRedis()
    monkeypatch.setattr(approvals, "get_redis_client", lambda: store)
    monkeypatch.setenv("LEARNHOUSE_LEARNING_OPS_UPSTREAM", "ops.test:9001")
    handler = handlers.Handlers(get_mcp_registry())
    principal = MCPPrincipal(
        regular_user, org.id, frozenset({"mcp:read", "mcp:write"}), "oauth", auth_method="password"
    )

    async def invoke(name, args=None, who=principal):
        result = await handler.call_tool(ctx_for(who), call(name, args or CALLS[name]))
        return result.structured_content

    return invoke


@pytest.fixture
def upstream(monkeypatch):
    calls = []
    groups = [{"id": 10, "members": True}]
    replies = []

    def respond(req):
        calls.append(req)
        if req.url.path == "/learning-ops/api/session":
            return httpx.Response(200, json={"user": {"id": 2}, "groups": groups})
        if req.method == "GET" and req.url.path == "/learning-ops/api/groups/10/plans":
            return httpx.Response(200, json=[SUMMARY])
        if req.url.path == "/learning-ops/api/groups/11/plans":
            return httpx.Response(200, json=[])
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    return calls, groups, replies


async def test_personal_connection_only(mcp, upstream):
    calls, _, _ = upstream
    who = MCPPrincipal(APITokenUser(id=1, org_id=1), 1, frozenset({"mcp:read", "mcp:write"}), "api_token")
    for name in CALLS:
        assert get_registry().get(name) is None
        spec = get_mcp_registry().get(name)
        assert spec.toolset == "study_plans" and spec.rights_bucket is None
        result = await mcp(name, who=who)
        if name in ("register_study_plan", "update_study_plan"):
            assert not spec.api_tokens and result["error"]["code"] == "unknown_tool"
        else:
            assert "本人のログイン" in spec.description
            assert result["error"]["code"] == "not_for_api_tokens"
    assert len(calls) == 0


async def test_only_the_manager_of_the_named_group(mcp, upstream):
    calls, groups, _ = upstream
    groups[:] = [{"id": 10, "member": True, "progress": True, "members": False}, {"id": 11, "members": True}]
    for name in CALLS:
        assert (await mcp(name))["error"]["code"] == "STUDY_FORBIDDEN"
    assert all(r.url.path.endswith("/session") for r in calls)
    for name in ("get_study_plan", "update_study_plan"):
        args = {**CALLS[name], "usergroup_uuid": "usergroup_11"}
        assert (await mcp(name, args))["error"]["code"] == "study_not_found"
    assert not any(r.url.path.endswith("/plans/7") for r in calls)


async def test_draft_and_group_list(mcp, upstream):
    calls, _, replies = upstream
    replies.append(httpx.Response(200, json=[]))
    assert (await mcp("list_study_plans"))["plans"][0]["id"] == 7
    assert "entries" in await mcp("draft_study_plan")
    assert str(calls[-1].url) == "http://ops.test:9001/learning-ops/api/groups/10/draft"
    assert json.loads(calls[-1].content)["weekdays"] == list(range(5))


@pytest.mark.parametrize("changed", ["version", "today"])
async def test_read_restarts_without_mixing_days(mcp, upstream, changed):
    calls, _, replies = upstream
    stale = {changed: 4 if changed == "version" else "2027-01-02"}
    for day, mismatch in [(0, {}), (0, stale), (1, {}), (2, {})]:
        replies.append(httpx.Response(200, json={**SUMMARY, **mismatch, "days": [day], "holidays": [day]}))
    result = await mcp("get_study_plan")
    assert result["days"] == result["holidays"] == [1, 2]
    assert [r.url.query for r in calls if r.url.path.endswith("/plans/7")] == [
        b"start=2027-01-01&end=2027-02-10",
        b"start=2027-02-11&end=2027-02-12",
    ] * 2
    replies.extend(httpx.Response(200, json={**SUMMARY, **stale}) for _ in range(2))
    assert (await mcp("get_study_plan"))["error"]["code"] == "STUDY_PLAN_CHANGED"


@pytest.mark.parametrize("name,method", [("register_study_plan", "POST"), ("update_study_plan", "PUT")])
async def test_approval_and_delegated_request(mcp, upstream, name, method, monkeypatch, caplog):
    calls, _, replies = upstream
    caplog.set_level(logging.INFO)
    audited = []
    record = handlers.audit.record

    def inspect(principal, org_id, spec, arguments, *args, **kwargs):
        audited.append(json.dumps(arguments))
        record(principal, org_id, spec, arguments, *args, **kwargs)

    monkeypatch.setattr(handlers.audit, "record", inspect)
    args = CALLS[name]
    for approve in (False, True):
        pending = (await mcp(name))["error"]
        assert pending["code"] == "approval_required"
        summary = pending["summary"]
        assert all(s in summary for s in ("実習班", "2027-01-01", "2027-02-12", "学習日数 2日"))
        assert ("明日以降を全部置き換える" in summary) == (method == "PUT")
        assert all(r.method == "GET" for r in calls)
        ident = pending["approval_id"]
        approvals.decide(ident, 2, approve)
        approved = {**args, "approval_id": ident}
        if not approve:
            assert (await mcp(name, approved))["error"]["code"] == "cancelled"
            continue
        assert (await mcp(name, {**approved, "name": "別名"}))["error"]["code"] == "approval_mismatch"
        replies.append(httpx.Response(201 if method == "POST" else 200, json=SUMMARY))
        assert (await mcp(name, approved))["id"] == 7
        assert (await mcp(name, approved))["error"]["code"] == "approval_expired"

    [req] = [r for r in calls if r.method != "GET"]
    assert req.method == method
    assert req.headers.get_list("origin") == ["http://ops.test:9001"]
    assert req.headers.get_list("content-type") == ["application/json"]
    token = req.headers["authorization"].removeprefix("Bearer ")
    claims = decode_jwt(token)
    assert claims["type"] == "access" and claims["purpose"] == "session" and claims["exp"] - claims["iat"] == 300
    assert claims["sub"] == "regular@test.com" and claims["amr"] == "password" and claims["sorg"] == 1
    sent = json.loads(req.content)
    assert sent["schedule"]["entries"][2]["chapter_uuid"] == "chapter_second"
    assert "usergroup_uuid" not in sent and "plan_id" not in sent
    if method == "PUT":
        assert (sent["version"], sent["today"]) == (2, "2026-12-31")
    leaked = token in caplog.text or any(token in args for args in audited) or ENTRY["theme"] in caplog.text
    assert len(audited) > 0 and not leaked


async def test_permission_revoked_before_approval(mcp, upstream):
    calls, groups, _ = upstream
    ident = (await mcp("register_study_plan"))["error"]["approval_id"]
    groups.clear()
    approvals.decide(ident, 2, True)
    result = await mcp("register_study_plan", {**REGISTER, "approval_id": ident})
    assert result["error"]["code"] == "STUDY_FORBIDDEN"
    assert all(r.method == "GET" for r in calls)


@pytest.mark.parametrize(
    "code,hint",
    [
        ("STUDY_PLAN_EXISTS", "一覧"),
        ("STUDY_PLAN_CHANGED", "読み直して"),
        ("STUDY_DAY_STARTED", "明日以降"),
        ("STUDY_HOLIDAY_CONFLICT", "日付"),
        ("STUDY_PLAN_EMPTY", "章"),
        ("STUDY_PLAN_TOO_LONG", "1,000"),
        ("STUDY_MATERIAL_UNAVAILABLE", "予定案"),
        ("STUDY_SECTION_UNAVAILABLE", "節"),
        ("STUDY_RANGE_INVALID", "開始日"),
        ("STUDY_FORBIDDEN", "権限"),
    ],
)
async def test_refusal_with_remedy(mcp, upstream, code, hint):
    _, _, replies = upstream
    status = (
        403 if code == "STUDY_FORBIDDEN" else 409 if code in ("STUDY_PLAN_CHANGED", "STUDY_PLAN_EXISTS") else 422
    )
    replies.append(httpx.Response(status, json={"detail": {"code": code, "message": ENTRY["theme"]}}))
    error = (await mcp("draft_study_plan"))["error"]
    assert error["code"] == code and hint in error["message"]
    assert ENTRY["theme"] not in error["message"]


@pytest.mark.parametrize(
    "status,detail,code",
    [
        (404, {"code": "NOT_FOUND", "message": ENTRY["theme"]}, "study_not_found"),
        (422, [{"loc": ["body"], "msg": ENTRY["theme"]}], "invalid_args"),
    ],
)
async def test_other_refusals_hide_the_body(mcp, upstream, status, detail, code):
    _, _, replies = upstream
    replies.append(httpx.Response(status, json={"detail": detail}))
    error = (await mcp("draft_study_plan"))["error"]
    assert error["code"] == code and ENTRY["theme"] not in error["message"]


async def test_unavailable_and_no_payload_in_errors(mcp, upstream, monkeypatch, caplog):
    calls, _, replies = upstream
    caplog.set_level(logging.INFO)
    monkeypatch.delenv("LEARNHOUSE_LEARNING_OPS_UPSTREAM")
    assert (await mcp("list_study_plans"))["error"]["code"] == "study_service_disabled"
    assert not calls
    monkeypatch.setenv("LEARNHOUSE_LEARNING_OPS_UPSTREAM", "ops.test:9001")
    replies.extend(
        [
            httpx.ReadTimeout(ENTRY["theme"]),
            httpx.ConnectError(ENTRY["theme"]),
            httpx.Response(502, text=ENTRY["theme"]),
            httpx.Response(200, text=ENTRY["theme"]),
        ]
    )
    for _ in range(4):
        error = (await mcp("draft_study_plan"))["error"]
        assert error["code"] == "study_service_unavailable"
        leaked = ENTRY["theme"] in caplog.text + str(error) or calls[-1].headers["authorization"] in caplog.text
        assert not leaked
