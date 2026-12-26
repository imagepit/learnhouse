"""The MCP tools and Web endpoints share package jobs and personal approvals."""

import json
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4

import mcp_types as types
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.courses import Course
from src.db.imagepit_packages import PackageJob
from src.db.mcp_oauth import MCPOAuthClient, MCPOAuthGrant
from src.db.organization_config import OrganizationConfig
from src.db.user_organizations import UserOrganization
from src.db.users import APITokenUser
from src.routers import mcp_oauth
from src.routers.courses import imagepit_packages
from src.security.mcp_auth import MCPPrincipal, current_mcp_principal
from src.security.rbac.constants import MAINTAINER_ROLE_ID
from src.services.ai.tools import get_mcp_registry, get_registry
from src.services.courses import package_jobs as jobs
from src.services.mcp import approvals, handlers, oauth
from src.tests.services.test_mcp_approvals import FakeRedis, MODERN, call, ctx_for
from src.tests.services.test_package_export import _activity, _chapter, _doc, _paragraph

SCOPES = frozenset(oauth.SUPPORTED_SCOPES)
LIST = "list_course_packages"
GET = "get_course_package_operation"
CHECK = "check_course_package"
RESTORE = "restore_course_package"
SETTINGS = "set_course_package_settings"
CLASSIFY = "classify_course_package"
SAVE = "save_course_package"
RETRY = "retry_course_package_save"
TOOLS = {LIST, GET, CHECK, RESTORE, SETTINGS, CLASSIFY, SAVE, RETRY}


def _key():
    return str(uuid4())


@pytest.fixture
async def mcp(db, engine, org, admin_user, monkeypatch):
    client_id, grant_uuid = _key(), _key()
    now = int(time.time())
    db.add(MCPOAuthClient(client_id=client_id, created_at=now))
    db.add(MCPOAuthGrant(
        grant_uuid=grant_uuid, client_id=client_id, org_id=org.id, user_id=admin_user.id,
        scope=" ".join(sorted(SCOPES)), created_at=now,
    ))
    await db.commit()
    fake = FakeRedis()
    monkeypatch.setattr(approvals, "get_redis_client", lambda: fake)
    monkeypatch.setattr(handlers, "_rate_limited", lambda _: False)
    monkeypatch.setenv("LEARNHOUSE_PACKAGE_DESTINATIONS", json.dumps({org.org_uuid: "test-route"}))
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    @asynccontextmanager
    async def factory():
        async with sessions() as session:
            yield session

    monkeypatch.setattr(handlers, "_async_session_factory", factory)
    return (
        handlers.Handlers(get_mcp_registry()),
        MCPPrincipal(admin_user, org.id, SCOPES, "oauth", "Synthetic client", grant_uuid=grant_uuid),
        fake,
    )


@pytest.fixture
async def web(db, org, admin_user):
    app = FastAPI()
    app.include_router(imagepit_packages.router, prefix="/packages")
    app.include_router(mcp_oauth.router, prefix="/mcp")
    signed_in = [admin_user]
    app.dependency_overrides[imagepit_packages.get_authenticated_non_api_token_user] = lambda: signed_in[0]
    app.dependency_overrides[mcp_oauth.get_current_user] = lambda: signed_in[0]
    app.dependency_overrides[get_db_session] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://example.invalid") as client:
        yield client, f"/packages/{org.id}", signed_in


@pytest.fixture
async def source(db, org):
    course, chapter = await _chapter(db, org, 1, "Synthetic training")
    await _activity(db, chapter, 10, 1, content=_doc(_paragraph("Private fixture material")))
    course.published = False
    await db.commit()
    return course.course_uuid


def _context(principal):
    ctx = ctx_for(principal, protocol=MODERN, elicit=True)
    ctx.request.query_params = {"toolsets": "course_packages"}
    return ctx


async def _call(mcp, name, args=None, *, who=None, via=None, state=None, responses=None):
    handler, principal, _ = mcp
    principal = who if who is not None else principal
    if via:
        name, args = via, {"name": name, "arguments": args or {}}
    token = current_mcp_principal.set(principal)
    try:
        result = await handler.call_tool(_context(principal), call(name, args, responses, state))
    finally:
        current_mcp_principal.reset(token)
    assert isinstance(result, types.CallToolResult), result
    return result.structured_content


async def _web_command(web, action, args):
    client, path, _ = web
    result = await client.post(path, json={"action": action, **args})
    assert result.status_code == 200, result.text
    return result.json()


async def _web_operation(web, operation_id):
    client, path, _ = web
    result = await client.get(f"{path}/operations/{operation_id}")
    assert result.status_code == 200, result.text
    return result.json()


async def _approval(web, approval_id, *, approve=True, status=200):
    client, _, _ = web
    result = await client.post(f"/mcp/approvals/{approval_id}", json={"approve": approve})
    assert result.status_code == status, result.text
    return result.json()


async def _confirmed_call(mcp, web, name, args):
    pending = await _call(mcp, name, args)
    assert pending["error"]["code"] == "approval_required", pending
    approval_id = pending["error"]["approval_id"]
    await _approval(web, approval_id)
    result = await _call(mcp, name, {**args, "approval_id": approval_id}, via="invoke_tool")
    assert "error" not in result, result
    return result


async def _transfer(db, operation_id, *, raw=None, file_id="private-file"):
    ticket = await jobs.claim_transfer(db, now=time.time())
    assert ticket["operation_id"] == operation_id
    await jobs.finish_transfer(
        db, **{key: ticket[key] for key in ("org_id", "operation_id", "lease", "sha256")},
        now=time.time(), file_id=file_id, raw=raw,
    )
    return ticket


async def _prepare(mcp, web, db, source, *, save_from_mcp=False):
    await _web_command(web, "settings", {"operation_id": _key(), "enabled": True})
    await _web_command(web, "classify", {"operation_id": _key(), "course_uuid": source, "category": "annual"})
    args = {"operation_id": _key(), "course_uuid": source}
    saved = (
        await _confirmed_call(mcp, web, SAVE, args)
        if save_from_mcp else await _web_command(web, "save", args)
    )
    return await _transfer(db, saved["operation_id"])


async def _verified(mcp, db, ticket, draft_name="Private draft"):
    selection = {"version": ticket["version"], "sha256": ticket["sha256"], "draft_name": draft_name}
    check_id = _key()
    out = await _call(mcp, CHECK, {**selection, "operation_id": check_id}, via="invoke_read_tool")
    assert out["status"] == "queued", out
    await _transfer(db, check_id, raw=ticket["payload"])
    checked = await _call(mcp, GET, {"operation_id": check_id})
    assert checked["status"] == "verified", checked
    assert checked["sha256"] == ticket["sha256"]
    assert checked["summary"]["counts"]["activities"] == 1
    assert "deadlines" not in checked["summary"]["review"]
    assert checked["expired"] is False
    assert "grades" in checked["summary"]["excluded"]
    assert checked["summary"]["restore_visibility"] == "private_draft"
    return {**selection, "check_id": check_id, "operation_id": checked["summary"]["restore_operation_id"]}


async def _course_count(db):
    return (await db.execute(select(func.count()).select_from(Course))).scalar_one()


async def test_web_save_mcp_restore_with_real_personal_approval(mcp, web, db, source, regular_user, caplog):
    caplog.set_level(logging.INFO, logger="learnhouse.mcp.audit")
    ticket = await _prepare(mcp, web, db, source)
    second = await _web_command(web, "save", {"operation_id": _key(), "course_uuid": source})
    await _transfer(db, second["operation_id"], file_id="another-private-file")

    listed = await _call(mcp, LIST, {"query": "synthetic"}, via="invoke_read_tool")
    assert listed["selection_required"] and len(listed["versions"]) == 2
    assert {row["version"] for row in listed["versions"]} == {ticket["version"], second["version"]}
    assert all(key not in json.dumps(listed) for key in ("private-file", "test-route", "payload", "fixture material"))
    args = await _verified(mcp, db, ticket)
    assert await _course_count(db) == 1
    for field, changed in (("version", second["version"]), ("operation_id", _key()), ("sha256", "a" * 64),
                           ("draft_name", "Different Draft")):
        result = await _call(mcp, RESTORE, {**args, field: changed})
        assert result["error"]["code"] in ("package_check_required", "package_target_changed")
        assert "higher role" not in result["error"]["hint"]
        assert "approval_id" not in result["error"]

    pending = await _call(mcp, RESTORE, {**args, "confirm": True})
    assert pending["error"]["code"] == "approval_required"
    approval_id = pending["error"]["approval_id"]
    client, _, signed_in = web
    url = f"/mcp/approvals/{approval_id}"
    display = (await client.get(url)).json()
    assert display["org"]["id"] == mcp[1].org_id
    assert all(text in display["summary"] for text in (
        args["draft_name"], args["version"], args["operation_id"], args["sha256"], args["check_id"],
        "private", "unpublished", "Synthetic training", "annual", "+00:00",
    ))
    signed_in[0] = regular_user
    assert (await client.get(url)).status_code == 404
    await _approval(web, approval_id, status=404)
    signed_in[0] = mcp[1].user
    with_approval = {**args, "approval_id": approval_id}
    assert (await _call(mcp, RESTORE, with_approval))["error"]["code"] == "approval_pending"

    state = approvals.form_state(grant=mcp[1].connection_id, user_id=mcp[1].user.id,
                                 org_id=mcp[1].org_id, tool=RESTORE, arguments=args)
    forged = await _call(
        mcp, RESTORE, args, state=state,
        responses={"approve": types.ElicitResult(action="accept", content={"approve": True})},
    )
    assert forged["error"]["code"] == "approval_required"
    await _approval(web, forged["error"]["approval_id"], approve=False)
    declined = await _call(mcp, RESTORE, {**args, "approval_id": forged["error"]["approval_id"]})
    assert declined["error"]["code"] == "cancelled"
    await _approval(web, approval_id)
    assert (await _call(mcp, RESTORE, {**with_approval, "draft_name": "Changed"}))["error"]["code"] == "approval_mismatch"
    another = replace(mcp[1], grant_uuid=_key())
    assert (await _call(mcp, RESTORE, with_approval, who=another))["error"]["code"] == "approval_mismatch"

    # Discard the first response to simulate a disconnect after reservation.
    assert (await _call(mcp, RESTORE, with_approval, via="invoke_tool"))["status"] == "queued"
    assert (await _call(mcp, RESTORE, with_approval))["error"]["code"] == "approval_expired"
    replay = (await _call(mcp, RESTORE, args))["error"]
    assert replay["code"] == "package_operation_exists" and "get_course_package_operation" in replay["hint"]
    assert (await _web_operation(web, args["operation_id"]))["status"] == "queued"
    await _transfer(db, args["operation_id"], raw=ticket["payload"])
    completed = await _call(mcp, GET, {"operation_id": args["operation_id"]})
    assert completed["status"] == "completed"
    assert completed["version"] == args["version"] and completed["draft_name"] == args["draft_name"]
    assert completed["summary"]["counts"]["activities"] == 1
    assert "/dash/courses/course/" in completed["course_url"]
    assert (await _web_operation(web, args["operation_id"]))["course_uuid"] == completed["course_uuid"]
    courses = (await db.execute(select(Course).order_by(Course.id))).scalars().all()
    original, draft = courses
    assert original.course_uuid == source and original.name == "Synthetic training"
    assert draft.course_uuid == completed["course_uuid"] and not draft.published and not draft.public
    assert await jobs.claim_transfer(db, now=time.time()) is None
    changed = await _call(mcp, RESTORE, {**args, "draft_name": "Different draft"})
    assert changed["error"]["code"] == "package_target_changed"
    assert changed["error"]["message"] == "operation_conflict"
    assert any(f"approval=link {approval_id}" in msg and "status=executed" in msg for msg in caplog.messages)
    assert not any("private-file" in msg or "fixture material" in msg for msg in caplog.messages)


async def test_mcp_save_and_web_restore_share_the_operation_ledger(mcp, web, db, source):
    ticket = await _prepare(mcp, web, db, source, save_from_mcp=True)
    saved = await _web_operation(web, ticket["operation_id"])
    assert saved["version"] == ticket["version"] and saved["status"] == "completed"
    args = await _verified(mcp, db, ticket, "Web draft")
    assert (await _web_command(web, "restore", args))["status"] == "queued"
    await _transfer(db, args["operation_id"], raw=ticket["payload"])
    restored = await _call(mcp, GET, {"operation_id": args["operation_id"]}, via="invoke_read_tool")
    assert restored["status"] == "completed" and restored["draft_name"] == "Web draft"
    assert restored["course_uuid"] != source
    assert await _course_count(db) == 2


@pytest.mark.parametrize("cause", ["role", "grant", "scope", "disabled", "verification", "settings", "approval"])
async def test_restore_rechecks_approval_and_permissions_before_execution(mcp, web, db, source, cause):
    ticket = await _prepare(mcp, web, db, source)
    args = await _verified(mcp, db, ticket)
    pending = await _call(mcp, RESTORE, args)
    approval_id = pending["error"]["approval_id"]
    await _approval(web, approval_id)
    who = mcp[1]
    if cause == "role":
        await db.execute(update(UserOrganization).where(UserOrganization.user_id == who.user.id)
                         .values(role_id=MAINTAINER_ROLE_ID))
    elif cause in ("grant", "scope"):
        change = {"revoked_at": int(time.time())} if cause == "grant" else {"scope": oauth.SCOPE_READ}
        await db.execute(update(MCPOAuthGrant).where(MCPOAuthGrant.grant_uuid == who.grant_uuid).values(**change))
    elif cause == "disabled":
        db.add(OrganizationConfig(org_id=who.org_id, config={"features": {"mcp": {"enabled": False}}},
                                  creation_date="", update_date=""))
    elif cause == "verification":
        await db.execute(update(PackageJob).where(PackageJob.operation_id == args["check_id"]).values(expires_at=1))
    elif cause == "settings":
        await _web_command(web, "settings", {"operation_id": _key(), "enabled": False})
    else:
        fake = mcp[2]
        key = approvals._KEY.format(approval_id)
        value, _ = fake.data[key]
        fake.data[key] = (value, 1)
    await db.commit()
    result = await _call(mcp, RESTORE, {**args, "approval_id": approval_id})
    assert result["error"]["code"] == {
        "approval": "approval_expired", "disabled": "mcp_disabled",
        "verification": "package_check_required", "settings": "package_check_required",
    }.get(cause, "preflight_denied")
    assert await jobs._job(db, who.org_id, args["operation_id"]) is None
    assert await _course_count(db) == 1


async def test_discovery_and_direct_calls_enforce_connection_and_tenant(mcp, db, other_org):
    handler, admin, _ = mcp
    assert not set(spec.name for spec in get_registry().specs()) & TOOLS
    visible = {tool.name for tool in (await handler.list_tools(_context(admin), None)).tools}
    assert TOOLS <= visible
    found = await _call(mcp, "search_tools", {"toolset": "course_packages"})
    assert {tool["name"] for tool in found["items"]} == TOOLS

    token_user = APITokenUser(id=9, user_uuid="token_example", org_id=admin.org_id, rights={})
    token = replace(admin, kind="api_token", user=token_user, grant_uuid=None)
    no_scope = replace(admin, scopes=frozenset({oauth.SCOPE_READ}))
    no_grant = replace(admin, grant_uuid=None)
    different_org = replace(admin, org_id=other_org.id)
    for who in (no_scope, token, no_grant, different_org):
        for tool, args in (
            (LIST, {}), (GET, {"operation_id": _key()}),
            (CHECK, {"operation_id": _key(), "version": _key(), "sha256": "a" * 64, "draft_name": "Draft"}),
        ):
            direct = await _call(mcp, tool, args, who=who)
            indirect = await _call(mcp, tool, args, who=who, via="invoke_read_tool")
            assert direct["error"]["code"] == indirect["error"]["code"]
        if who in (no_scope, token):
            tools = (await handler.list_tools(_context(who), None)).tools
            assert not {tool.name for tool in tools} & TOOLS
            found = await _call(mcp, "search_tools", {"query": "course package"}, who=who)
            assert not {tool["name"] for tool in found["items"]} & TOOLS
    assert (await _call(mcp, LIST, {"org_id": other_org.id}))["error"]["code"] == "invalid_args"

    await db.execute(update(UserOrganization).where(UserOrganization.user_id == admin.user.id)
                     .values(role_id=MAINTAINER_ROLE_ID))
    await db.commit()
    args = {"operation_id": _key(), "enabled": True}
    for via in (None, "invoke_tool"):
        result = await _call(mcp, SETTINGS, args, via=via)
        assert result["error"]["code"] == "preflight_denied"
        assert "approval_id" not in result["error"]
    for tool, args in (
        (LIST, {}), (GET, {"operation_id": _key()}),
        (CHECK, {"operation_id": _key(), "version": _key(), "sha256": "a" * 64, "draft_name": "Draft"}),
    ):
        for via in (None, "invoke_read_tool"):
            assert (await _call(mcp, tool, args, via=via))["error"]["code"] == "preflight_denied"


async def test_reserved_restore_stops_when_admin_role_is_revoked(mcp, web, db, source):
    ticket = await _prepare(mcp, web, db, source)
    args = await _verified(mcp, db, ticket)
    assert (await _confirmed_call(mcp, web, RESTORE, args))["status"] == "queued"
    await db.execute(update(UserOrganization).where(UserOrganization.user_id == mcp[1].user.id)
                     .values(role_id=MAINTAINER_ROLE_ID))
    await db.commit()
    assert await jobs.claim_transfer(db, now=time.time()) == {"rejected": True}
    outcome = await jobs._job(db, mcp[1].org_id, args["operation_id"])
    assert outcome.status == "failed" and outcome.reason == "permission_revoked"
    assert await _course_count(db) == 1


async def test_classification_settings_and_retry_require_link_approval(mcp, web, db, source):
    unsaved = await _confirmed_call(mcp, web, SAVE, {"operation_id": _key(), "course_uuid": source})
    assert unsaved["status"] == "unsaved"
    classified = await _confirmed_call(mcp, web, CLASSIFY, {
        "operation_id": _key(), "course_uuid": source, "category": "newhire", "year": 2027,
    })
    assert classified["summary"] == {"category": "newhire", "year": 2027}
    assert (await _confirmed_call(mcp, web, SETTINGS, {"operation_id": _key(), "enabled": True}))["status"] == "completed"
    retry_args = {"operation_id": _key(), "target_operation_id": unsaved["operation_id"], "version": unsaved["version"]}
    assert (await _call(mcp, RETRY, {**retry_args, "version": _key()}))["error"]["code"] == "package_target_changed"
    retried = await _confirmed_call(mcp, web, RETRY, retry_args)
    assert retried["status"] == "queued" and retried["version"] == unsaved["version"]
    assert (await _web_operation(web, unsaved["operation_id"]))["status"] == "queued"


async def test_retry_autosave_exposes_transfer_status_under_the_new_personal_id(mcp, web, db, source):
    await _web_command(web, "settings", {"operation_id": _key(), "enabled": True})
    await db.execute(update(Course).where(Course.course_uuid == source).values(published=True))
    await db.commit()
    version, = (await _call(mcp, LIST, {}))["versions"]
    assert version["status"] == "unsaved"
    await _web_command(web, "classify", {
        "operation_id": _key(), "course_uuid": source, "category": "annual",
    })
    retry = {"operation_id": _key(), "version": version["version"], "target_operation_id": version["operation_id"]}
    pending = (await _call(mcp, RETRY, retry))["error"]
    approval_id = pending["approval_id"]
    display = (await web[0].get(f"/mcp/approvals/{approval_id}")).json()
    assert "Synthetic training" in display["summary"] and version["version"] in display["summary"]
    assert "+00:00" in display["summary"] and "private-file" not in display["summary"]
    await _approval(web, approval_id)
    queued = await _call(mcp, RETRY, {**retry, "approval_id": approval_id})
    assert queued["status"] == "queued" and queued["summary"]["request_status"] == "completed"
    lookup = {"operation_id": retry["operation_id"]}
    assert (await _call(mcp, GET, lookup))["status"] == "queued"
    assert (await _call(mcp, GET, {"operation_id": version["operation_id"]}))["error"]["code"] == "http_404"
    await _transfer(db, version["operation_id"])
    assert (await _call(mcp, GET, lookup))["status"] == "completed"


async def test_expired_verification_requires_another_check_not_another_role(mcp, web, db, source):
    ticket = await _prepare(mcp, web, db, source)
    args = await _verified(mcp, db, ticket, draft_name="TypeScript　基礎")
    await db.execute(update(PackageJob).where(PackageJob.operation_id == args["check_id"]).values(expires_at=1))
    await db.commit()
    expired = await _call(mcp, GET, {"operation_id": args["check_id"]})
    assert expired["expired"] and expired["status"] == "expired"
    assert "restore_operation_id" not in expired["summary"]
    error = (await _call(mcp, RESTORE, args))["error"]
    assert error["code"] == "package_check_required" and "check_course_package" in error["hint"]
