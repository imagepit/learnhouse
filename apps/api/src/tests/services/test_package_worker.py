"""Application side of the two independent package jobs."""
import json
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.courses import Course
from src.db.imagepit_packages import PackageJob, PackageVersion
from src.services.courses import package_jobs as jobs
from src.services.courses import package_worker as worker
from src.tests.routers import test_imagepit_packages as api


@pytest.fixture
async def work(db, org, admin_user, engine, monkeypatch, tmp_path):
    root = tmp_path.resolve() / "exchange"
    root.mkdir()
    course, chapter = await api._chapter(db, org, 1, "Original")
    await api._activity(db, chapter, 10, 1, content={"type": "doc", "content": []})
    await db.commit()
    monkeypatch.setenv("LEARNHOUSE_PACKAGE_DESTINATIONS", json.dumps({org.org_uuid: "dev"}))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    # Seconds ahead of the real clock: saves and edits are stamped with real time.
    now = [2]
    user, oid = admin_user.id, org.id

    async def command(kind, **fields):
        args = {"operation_id": str(uuid4()), **fields}
        return await jobs.package_command(db, oid, user, kind, args)

    await command("settings", enabled=True)
    await command("classify", course_uuid=course.course_uuid, category="annual")

    async def run(**kwargs):
        return await worker.run_once(root, factory=factory, clock=lambda: time.time() + now[0], **kwargs)

    return root, factory, course, command, run, now


def _result(root, operation, *, data=None, patch=None):
    request, = (root / operation).glob("*/request.json")
    ticket = json.loads(request.read_bytes())
    assert ticket.keys() == set(worker._TRANSFER)
    assert "payload" not in ticket
    receipt = {k: ticket[k] for k in worker._ECHO}
    receipt.update(error=None, drive_file_id="file_" + ticket["version"])
    if data is not None:
        (request.parent / "download.zip").write_bytes(data)
    (request.parent / "result.json").write_text(json.dumps(receipt | (patch or {})))
    return request.parent


async def test_transfer_two_revisions_recover_original_and_reject_duplicates(work, db, org):
    root, factory, course, command, run, now = work
    first = await command("save", course_uuid=course.course_uuid)
    course.name = "Revision"
    await db.commit()
    now[0] += jobs._PACKAGE_QUIET_SECONDS
    assert (await run(batch=2))["staged"] == 2
    assert (await run())["received"] == 0
    uploads = list(root.glob("*/*/upload.zip"))
    assert len(uploads) == 2
    archive = {}
    for upload in uploads:
        request = json.loads((upload.parent / "request.json").read_bytes())
        archive[request["version"]] = upload.read_bytes()
        _result(root, request["operation_id"])
    assert len(set(archive.values())) == 2
    assert (await run())["received"] == 2
    assert not list(root.iterdir())
    versions = (await db.execute(select(PackageVersion))).scalars().all()
    entries = [{k: getattr(v, k) for k in worker._CATALOG} for v in versions]
    report = {"quarantined": 0, "versions": entries}
    entries[0]["created_at"] = round(entries[0]["created_at"], 6)
    assert (await worker.recover_index(report, factory=factory))["unchanged"] == 2
    await db.execute(delete(PackageJob))
    await db.execute(delete(PackageVersion))
    await db.commit()
    db.expunge_all()
    assert (await worker.recover_index(report, factory=factory))["recovered"] == 2
    conflict = {"versions": [entries[0] | {"size": 1}, entries[1] | {"destination": "wrong"}], "quarantined": 1}
    assert (await worker.recover_index(conflict, factory=factory))["quarantined"] == 3
    with pytest.raises(ValueError):
        await worker.recover_index({"versions": [entries[0], entries[0]], "quarantined": 0}, factory=factory)
    original = first["version"]
    selection = dict(version=original, sha256=worker.digest(archive[original]), draft_name="Private")
    check = await command("check", **selection)
    await run()
    _result(root, check["operation_id"], data=archive[original])
    assert (await run())["received"] == 1
    validated = await jobs._job(db, org.id, check["operation_id"])
    restore = await command("restore", operation_id=validated.summary["restore_operation_id"],
                            check_id=check["operation_id"], **selection)
    await run()
    _result(root, restore["operation_id"], data=archive[original])
    assert (await run())["received"] == 1
    result = await jobs._job(db, org.id, restore["operation_id"])
    assert result.course_uuid and result.status == "completed"
    assert not (await run())["staged"] and not list(root.iterdir())
    assert len((await db.execute(select(Course))).scalars().all()) == 2


@pytest.mark.parametrize("patch", [
    {"org_uuid": "org_wrong"}, {"version": "wrong"}, {"sha256": "f" * 64},
    {"lease": "other"}, {"drive_file_id": "../untrusted"},
    {"error": "storage_full", "drive_file_id": None},
])
async def test_malformed_or_refused_receipt_never_completes(work, patch, db, org):
    root, _, course, command, run, _ = work
    save = await command("save", course_uuid=course.course_uuid)
    await run()
    _result(root, save["operation_id"], patch=patch)
    assert (await run())["failed"] == 1
    version = await jobs._version(db, org.id, save["version"], payload=True)
    assert version.status == "failed" and version.payload and not list(root.iterdir())
    assert version.reason == (patch.get("error") or "archive_mismatch")


async def test_expired_receipt_and_interrupted_staging(work, db, org, monkeypatch):
    root, _, course, command, run, now = work
    save = await command("save", course_uuid=course.course_uuid)
    await run()
    directory = _result(root, save["operation_id"])
    now[0] += jobs.LEASE_SECONDS
    assert (await run())["staged"] == 1
    assert not directory.exists()
    now[0] += jobs.LEASE_SECONDS
    await run()
    now[0] += jobs.LEASE_SECONDS
    assert (await run())["failed"] == 1
    assert (await jobs._job(db, org.id, save["operation_id"])).reason == "transfer_timeout"
    await command("retry", target_operation_id=save["operation_id"])
    assert (await jobs._job(db, org.id, save["operation_id"])).attempt == 0
    with monkeypatch.context() as patch:
        def stop(*args):
            raise OSError("interrupted")

        patch.setattr(Path, "rename", stop)
        assert (await run())["failed"] == 1
    assert not list(root.iterdir())
    await command("retry", target_operation_id=save["operation_id"])
    await command("settings", enabled=False)
    assert (await run())["failed"] == 1


async def test_no_symlinks_or_partial_files_and_parallel_receipt_handling(work, monkeypatch, tmp_path):
    root, _, course, command, run, _ = work
    external = tmp_path / "leave"
    external.write_bytes(b"unchanged")
    link = root / str(uuid4())
    link.symlink_to(tmp_path)
    with pytest.raises(ValueError):
        worker._path(link)
    with pytest.raises(OSError):
        worker._read(link, 100)
    with pytest.raises(ValueError):
        worker._read(external, 1)
    old = root / str(uuid4()) / ("." + str(uuid4()))
    old.mkdir(parents=True)
    (old / "upload.zip").write_bytes(b"partial")
    save = await command("save", course_uuid=course.course_uuid)
    await run()
    assert link.is_symlink() and not old.exists()
    directory = _result(root, save["operation_id"])
    (directory / "result.json").unlink()
    (directory / "result.json").symlink_to(external)

    async def skip(*args):
        return None

    async def race(*args, **kwargs):
        raise HTTPException(409)

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_one", skip)
        assert not (await run(batch=0))["received"]
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "finish_transfer", race)
        assert not (await run())["received"]
    assert (await run())["failed"] == 1
    assert external.read_bytes() == b"unchanged"


async def test_worker_entry_points(tmp_path, monkeypatch):
    report = tmp_path / "index.json"
    report.write_text('{"versions":[],"quarantined":0}')

    async def noop(value):
        return value

    monkeypatch.setattr(worker, "run_once", noop)
    monkeypatch.setattr(worker, "recover_index", noop)
    assert await worker.main(["--root", str(tmp_path)]) == tmp_path
    assert (await worker.main(["--recover", str(report)]))["versions"] == []


async def test_only_the_active_transfer_has_a_lease_when_queue_is_long(work):
    root, _, course, command, run, now = work
    pending = [await command("save", course_uuid=course.course_uuid) for _ in range(12)]
    assert (await run())["staged"] == 1
    for index, save in enumerate(pending):
        now[0] += 110
        assert (await run())["staged"] == 0
        assert len(list(root.glob("*/*/request.json"))) == 1
        _result(root, save["operation_id"])
        result = await run()
        assert result == {"received": 1, "failed": 0, "staged": int(index + 1 < len(pending))}
    assert not list(root.iterdir())
