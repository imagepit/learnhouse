"""One application-side pass. The Drive identity never enters this process."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import shutil
import stat
import time
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select

from src.core.events.database import _async_session_factory
from src.db.imagepit_packages import PackageJob, PackageVersion
from src.db.organizations import Organization
from src.services.courses import package_jobs as jobs
from src.services.courses.transfer.package_format import MAX_FILES, MAX_TOTAL_BYTES, canonical, digest

_UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
_FILE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_SHA = re.compile(r"[0-9a-f]{64}")
_LIMIT = MAX_TOTAL_BYTES + 256 * MAX_FILES
_ECHO = ("schema", "operation_id", "lease", "org_uuid", "version", "kind", "size", "sha256")
_TRANSFER = (*_ECHO, "lease_until", "course_uuid", "course_name", "category", "year", "destination", "drive_file_id")
_CATALOG = {"org_uuid", "course_uuid", "course_name", "version", "revision", "created_at",
            "category", "year", "destination", "size", "sha256", "content_sha256", "drive_file_id"}


def _valid(ok):
    if not ok:
        raise ValueError("invalid_exchange")


def _path(root, *parts):
    path = root
    for part in parts:
        _valid(_UUID.fullmatch(part))
        path = path / part
    _valid(path.is_absolute() and path.resolve() == path)
    return path


def _read(path, maximum):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        _valid(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= maximum)
        data = stream.read(maximum + 1)
        _valid(len(data) == info.st_size)
        return data


def _publish(root, ticket):
    target = _path(root, ticket["operation_id"], ticket["lease"])
    target.parent.mkdir(mode=0o700, exist_ok=True)
    pending = target.with_name("." + target.name)
    pending.mkdir(mode=0o700)
    try:
        request = {**ticket, "schema": 1}
        if ticket["kind"] == "save":
            with (pending / "upload.zip").open("xb") as stream:
                stream.write(ticket["payload"])
        with (pending / "request.json").open("xb") as stream:
            stream.write(canonical({k: request[k] for k in _TRANSFER}))
        pending.rename(target)
    finally:
        shutil.rmtree(pending, ignore_errors=True)


def _receipt(path, job, version):
    expected = dict(schema=1, operation_id=job.operation_id, lease=job.lease, org_uuid=version.org_uuid,
                    version=job.version, kind=job.kind, size=version.size, sha256=version.sha256)
    result = json.loads(_read(path / "result.json", 16384))
    _valid(isinstance(result, dict) and result.keys() == {*_ECHO, "drive_file_id", "error"}
           and canonical({k: result[k] for k in _ECHO}) == canonical(expected))
    if result["error"] is not None:
        _valid(isinstance(result["error"], str) and result["error"])
        return {"error": result["error"]}
    file_id = result["drive_file_id"]
    _valid(isinstance(file_id, str) and _FILE.fullmatch(file_id))
    raw = None
    if job.kind != "save":
        raw = _read(path / "download.zip", min(version.size, _LIMIT))
        _valid(len(raw) == version.size and digest(raw) == version.sha256)
    return dict(raw=raw, sha256=version.sha256, file_id=file_id)


def _clean(root, active):
    # Only UUID pairs belong to the spool. Never follow a symlink to a directory.
    for op in root.iterdir():
        if not _UUID.fullmatch(op.name) or op.is_symlink() or not op.is_dir():
            continue
        for directory in op.iterdir():
            lease = directory.name.removeprefix(".")
            if (_UUID.fullmatch(lease) and (op.name, lease) not in active
                    and not directory.is_symlink() and directory.is_dir()):
                shutil.rmtree(directory)
        if not any(op.iterdir()):
            op.rmdir()


async def _settle(db, root, job, version, clock):
    now = clock()
    identity = dict(org_id=job.org_id, operation_id=job.operation_id, lease=job.lease)
    try:
        directory = _path(root, job.operation_id, job.lease)
        if job.lease_until <= now:
            # A crashed attempt gets a fresh lease. Don't accept its late receipt.
            if job.attempt < 3:
                return "expired"
            await jobs._terminate(db, job, version, "transfer_timeout", now)
            return "failed"
        if not (directory / "result.json").exists():
            return "pending"
        result = await asyncio.to_thread(_receipt, directory, job, version)
    except (OSError, ValueError, RecursionError):
        result = {"error": "archive_mismatch"}
    await jobs.finish_transfer(db, **identity, now=clock(), **result)
    return (await jobs._job(db, identity["org_id"], identity["operation_id"])).status


async def run_once(root: Path, *, factory=_async_session_factory, clock=time.time, batch=1):
    """Process receipts before staging new work. An empty queue is a successful pass."""
    root = _path(root)
    _valid(root.is_dir() and root != root.parent)
    counts = dict(staged=0, failed=0, received=0)
    async with factory() as db:
        await db.run_sync(jobs.finalize_candidates, now=clock())
        await db.commit()
        running = (await db.execute(select(PackageJob.id).where(PackageJob.status == "running"))).scalars().all()
    for row_id in running:
        async with factory() as db:
            job = await jobs._one(db, select(PackageJob).where(
                PackageJob.id == row_id, PackageJob.status == "running").with_for_update(skip_locked=True))
            if job is None:
                continue
            version = await jobs._version(db, job.org_id, job.version)
            try:
                status = await _settle(db, root, job, version, clock)
            except HTTPException:
                continue
            if status not in ("expired", "pending"):
                counts["failed" if status == "failed" else "received"] += 1
    # A single Drive process drains this queue serially. Do not start the lease
    # of the next job while its predecessor is still waiting for a receipt.
    async with factory() as db:
        active = (await db.execute(select(PackageJob.id).where(
            PackageJob.status == "running", PackageJob.lease_until > clock(),
        ))).all()
    for _ in range(max(0, batch - len(active))):
        async with factory() as db:
            ticket = await jobs.claim_transfer(db, now=clock())
            if not ticket:
                break
            if ticket.get("rejected"):
                counts["failed"] += 1
                continue
            try:
                await asyncio.to_thread(_publish, root, ticket)
                counts["staged"] += 1
            except (ValueError, OSError):
                await jobs.finish_transfer(db, org_id=ticket["org_id"], operation_id=ticket["operation_id"],
                                           lease=ticket["lease"], now=clock(), error="transfer_failed")
                counts["failed"] += 1
    async with factory() as db:
        active = set((await db.execute(select(PackageJob.operation_id, PackageJob.lease).where(
            PackageJob.status == "running"))).all())
    await asyncio.to_thread(_clean, root, active)
    return counts


def _catalog_entry(entry):
    _valid(isinstance(entry, dict) and entry.keys() == _CATALOG)
    _valid(all(isinstance(entry[key], str) and entry[key] for key in _CATALOG - {"year", "size", "created_at"}))
    _valid(_UUID.fullmatch(entry["version"]) and _FILE.fullmatch(entry["drive_file_id"])
           and _FILE.fullmatch(entry["org_uuid"]) and _FILE.fullmatch(entry["course_uuid"])
           and _SHA.fullmatch(entry["sha256"]) and _SHA.fullmatch(entry["content_sha256"])
           and type(entry["size"]) is int and 0 < entry["size"] <= _LIMIT
           and type(entry["created_at"]) in (int, float) and math.isfinite(entry["created_at"])
           and ((entry["category"] == "annual" and entry["year"] is None)
                or (entry["category"] == "newhire" and type(entry["year"]) is int and 1900 <= entry["year"] <= 9999)))


async def recover_index(report, *, factory=_async_session_factory):
    """Explicit operator-only replay of an offline, independently verified Drive inventory."""
    _valid(isinstance(report, dict) and report.keys() == {"versions", "quarantined"}
           and isinstance(report["versions"], list) and type(report["quarantined"]) is int)
    counts = dict(recovered=0, unchanged=0, quarantined=report["quarantined"])
    seen = set()
    async with factory() as db:
        for entry in report["versions"]:
            _catalog_entry(entry)
            org = entry["org_uuid"]
            key = (org, entry["version"])
            _valid(key not in seen)
            seen.add(key)
            org_id = await jobs._one(db, select(Organization.id).where(
                Organization.org_uuid == org).with_for_update(key_share=True))
            config = await jobs._settings(db, org_id)
            if not config or config.destination != entry["destination"] or config.destination != jobs.destination_for(org):
                counts["quarantined"] += 1
                continue
            prior = await jobs._one(db, select(PackageVersion).where(
                PackageVersion.org_id == org_id, PackageVersion.version == entry["version"]))
            if prior:
                # The ISO timestamp in the ZIP retains microseconds, the DB stores double seconds.
                same = (prior.status == "completed" and abs(prior.created_at - entry["created_at"]) < 1e-6
                        and all(getattr(prior, k) == entry[k] for k in _CATALOG - {"created_at"}))
                counts["unchanged" if same else "quarantined"] += 1
                continue
            db.add(PackageVersion(**entry, org_id=org_id, origin="recovered", generation=config.generation,
                                  status="completed", ready_at=entry["created_at"]))
            counts["recovered"] += 1
        await db.commit()
    return counts


async def main(argv=None):
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--root", type=Path)
    mode.add_argument("--recover", type=Path)
    args = parser.parse_args(argv)
    if args.recover:
        return await recover_index(json.loads(_read(args.recover, 16 * 1024 * 1024)))
    return await run_once(args.root)


if __name__ == "__main__":
    try:
        result = asyncio.run(main())
    except Exception:
        print('{"error":"package_worker_failed"}')
        raise SystemExit(1) from None
    print(json.dumps(result))
    raise SystemExit(1 if result.get("failed") or result.get("quarantined") else 0)
