"""Org gates and end-to-end commands, with a private in-memory transport."""
import json
import time
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.courses import Course
from src.db.imagepit_packages import PackageJob, PackageVersion
from src.db.user_organizations import UserOrganization
from src.routers.courses.imagepit_packages import router
from src.security.api_token_utils import get_authenticated_non_api_token_user
from src.services.courses import package_jobs as jobs
from src.tests.services.test_package_export import _chapter, _activity


def _key():
    return str(uuid4())


@pytest.fixture
async def surface(db, admin_user, org, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    current = [admin_user]

    def user():
        if not current[0]:
            raise HTTPException(401)
        return current[0]

    app.dependency_overrides[get_authenticated_non_api_token_user] = user
    app.dependency_overrides[get_db_session] = lambda: db
    monkeypatch.setenv("LEARNHOUSE_PACKAGE_DESTINATIONS", json.dumps({org.org_uuid: "test-route"}))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://example.invalid") as client:
        yield client, current, f"/{org.id}"


@pytest.fixture
async def subject(db, org):
    course, chapter = await _chapter(db, org, 1, "Archived course")
    await _activity(db, chapter, 10, 1, content={"type": "doc", "content": []})
    course.published = False
    await db.commit()
    return course.course_uuid


async def _send(surface, action, expected=200, **args):
    client, _, path = surface
    response = await client.post(path, json={"action": action, "operation_id": _key(), **args})
    assert response.status_code == expected, response.text
    return response.json()


async def _list(surface):
    client, _, path = surface
    response = await client.get(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert all(k not in response.text for k in (
        "test-route", "payload", "drive_file_id", "solution_code", "test_cases", "private-file"))
    return response.json()


async def _configured(surface, subject):
    await _send(surface, "settings", enabled=True)
    await _send(surface, "classify", course_uuid=subject, category="newhire", year=2027)
    return await _send(surface, "save", course_uuid=subject)


async def _finish(db, ticket, now=None, **options):
    args = {k: ticket[k] for k in ("org_id", "operation_id", "lease", "sha256")}
    args.update(now=now or time.time(), file_id="private-file")
    await jobs.finish_transfer(db, **(args | options))


@pytest.mark.parametrize("role", [None, 2, 3, 4])
async def test_admin_membership_is_required_for_every_operation(
    surface, regular_user, other_org, db, role, subject,
):
    client, current, path = surface
    key = _key()
    assert (await client.get(f"/{other_org.id}")).status_code == 403
    assert (await client.get(f"{path}/operations/{key}")).status_code == 404
    if role:
        membership = (await db.execute(select(UserOrganization).where(
            UserOrganization.user_id == regular_user.id))).scalar_one()
        membership.role_id = role
        await db.commit()
    current[0] = regular_user if role else None
    expected = 403 if role else 401
    assert (await client.get(path)).status_code == expected
    assert (await client.get(f"{path}/operations/{key}")).status_code == expected
    selection = {"version": key, "sha256": "a" * 64, "draft_name": "Private"}
    for action, args in (
        ("settings", {"enabled": True}), ("classify", {"course_uuid": subject, "category": "annual"}),
        ("save", {"course_uuid": subject}), ("retry", {"target_operation_id": key}),
        ("check", selection), ("restore", {**selection, "check_id": key}),
    ):
        await _send(surface, action, expected, **args)


async def test_private_archive_round_trip_and_restart(surface, subject, db, engine, org, admin_user):
    client, _, path = surface
    actor, org_id = admin_user.id, org.id
    assert not (await _list(surface))["settings"]["enabled"]
    save = await _configured(surface, subject)
    assert save["status"] == "queued"
    ticket = await jobs.claim_transfer(db, now=time.time())
    assert ticket["category"] == "newhire" and ticket["year"] == 2027 and ticket["payload"]
    await _finish(db, ticket)
    version = (await _list(surface))["versions"][0]
    assert version["status"] == "completed" and version["version"] == save["version"]
    assert (await jobs._version(db, org_id, save["version"], payload=True)).payload is None
    await _send(surface, "classify", course_uuid=subject, category="annual")
    assert (await _list(surface))["versions"][0]["year"] == 2027
    # SQLite disables the application's ON DELETE CASCADE constraints by default.
    await db.execute(text("PRAGMA foreign_keys=ON"))
    source = (await db.execute(select(Course).where(Course.course_uuid == subject))).scalar_one()
    await db.delete(source)
    await db.commit()
    assert (await _list(surface))["versions"] == [version]
    selected = dict(version=save["version"], sha256=ticket["sha256"], draft_name="Restored course")
    preflight = await _send(surface, "check", **selected)
    read = await jobs.claim_transfer(db, now=time.time())
    await _finish(db, read, raw=ticket["payload"])
    verified = (await client.get(f"{path}/operations/{preflight['operation_id']}")).json()
    assert verified["status"] == "verified"
    assert verified["summary"]["counts"]["activities"] == 1
    assert verified["summary"]["published"] is False
    args = dict(selected, check_id=verified["operation_id"], operation_id=verified["summary"]["restore_operation_id"])
    await _send(surface, "restore", 409, **(args | {"draft_name": "Changed"}))
    await _send(surface, "restore", 409, **(args | {"operation_id": _key()}))
    start = await _send(surface, "restore", **args)
    assert start == await _send(surface, "restore", **args)
    restore = await jobs.claim_transfer(db, now=time.time())
    await _finish(db, restore, raw=ticket["payload"])
    async with AsyncSession(engine, expire_on_commit=False) as fresh:
        after = await jobs.package_command(fresh, org_id, actor, "restore", args)
        assert after["status"] == "completed" and after["course_uuid"] != subject, after.get("reason")
        courses = (await fresh.execute(select(Course))).scalars().all()
        assert len(courses) == 1 and not courses[0].published and courses[0].course_uuid == after["course_uuid"]
    await _send(surface, "restore", 409, **(args | {"draft_name": "Changed"}))
    assert await jobs.claim_transfer(db, now=time.time()) is None


async def test_unsaved_version_can_retry_after_configuration(surface, db, subject, monkeypatch):
    client, _, path = surface
    config = (await _list(surface))["settings"]
    assert config["destination_assigned"] and not config["destination_ready"]
    save = await _send(surface, "save", course_uuid=subject)
    assert save["reason"] == "destination_missing"
    retry = {"target_operation_id": save["operation_id"]}
    await _send(surface, "retry", 409, **retry)
    await _send(surface, "settings", 422, enabled=True, destination="untrusted")
    await _send(surface, "settings", enabled=True)
    await _send(surface, "retry", 409, **retry)
    await _send(surface, "classify", 422, course_uuid=subject, category="newhire")
    await db.rollback()
    await _send(surface, "classify", course_uuid=subject, category="annual")
    await _send(surface, "retry", **retry)
    ticket = await jobs.claim_transfer(db, now=time.time())
    assert ticket["version"] == save["version"]
    assert (await client.get(path + "?before=1")).json()["versions"] == []
    await _finish(db, ticket, error="untrusted error with details")
    assert (await _list(surface))["versions"][0]["reason"] == "transfer_failed"
    await _send(surface, "retry", **retry)
    current = await jobs.claim_transfer(db, now=time.time())
    await _finish(db, current)
    await _send(surface, "retry", 409, **retry)
    await _send(surface, "check", draft_name="TypeScript　基礎", version=save["version"], sha256=ticket["sha256"])
    for name in (" ", "https://example.invalid", "/local", " /local", "bad\nname", "bad\u2028name"):
        await _send(surface, "check", 422, draft_name=name, version=save["version"], sha256=ticket["sha256"])
    monkeypatch.setenv("LEARNHOUSE_PACKAGE_DESTINATIONS", "not-json")
    assert not (await _list(surface))["settings"]["destination_ready"]


async def test_expired_lease_and_role_revocation_cannot_commit(surface, subject, db, admin_user):
    await _configured(surface, subject)
    first = await jobs.claim_transfer(db, now=time.time())
    second = await jobs.claim_transfer(db, now=first["lease_until"])
    assert second["lease"] != first["lease"]
    with pytest.raises(HTTPException, match="stale_result"):
        await _finish(db, first)
    membership = (await db.execute(select(UserOrganization).where(
        UserOrganization.user_id == admin_user.id))).scalar_one()
    membership.role_id = 2
    await db.commit()
    await _finish(db, second, now=first["lease_until"] + 2)
    version = (await db.execute(select(PackageVersion))).scalar_one()
    assert version.reason == "permission_revoked" and version.status == "failed"


async def test_automatic_job_requires_current_authorization(db, surface, subject, org):
    await _configured(surface, subject)
    job = (await db.execute(select(PackageJob).where(PackageJob.kind == "save"))).scalar_one()
    job.actor_id = None
    await db.commit()
    await _send(surface, "settings", enabled=False)
    assert await jobs.claim_transfer(db, now=time.time()) == {"rejected": True}
    assert job.status == "failed" and job.reason == "autosave_disabled"
    assert job.events[-1]["reason"] == job.reason


async def test_preflight_expires_and_configuration_changes_invalidate_confirmation(surface, db, subject):
    await _configured(surface, subject)
    now = time.time()
    ticket = await jobs.claim_transfer(db, now=now)
    await _finish(db, ticket)
    selected = dict(version=ticket["version"], sha256=ticket["sha256"], draft_name="Private")
    preflight = await _send(surface, "check", **selected)
    read = await jobs.claim_transfer(db, now=now)
    await _finish(db, read, raw=ticket["payload"])
    result = (await _list(surface))["operations"][0]
    assert "binding" not in result["summary"]
    args = dict(selected, check_id=preflight["operation_id"],
                operation_id=result["summary"]["restore_operation_id"])
    await _send(surface, "restore", **args)
    # An accepted restore may wait in the Drive queue past the preflight expiry.
    restore = await jobs.claim_transfer(db, now=result["expires_at"] + 1)
    await _finish(db, restore, now=result["expires_at"] + 2, raw=ticket["payload"])
    assert (await _list(surface))["operations"][0]["status"] == "completed"
    await _send(surface, "check", **selected)
    await _send(surface, "settings", enabled=False)
    assert await jobs.claim_transfer(db, now=now) == {"rejected": True}
    assert (await _list(surface))["operations"][0]["reason"] == "check_required"
    await _send(surface, "check", 409, **(selected | {"sha256": "0" * 64}))
    assert len((await db.execute(select(Course))).scalars().all()) == 2
