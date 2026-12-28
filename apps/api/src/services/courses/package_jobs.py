"""Freeze private course packages in the transaction that changes the course."""

import asyncio
import json
import os
import re
import time
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, tuple_
from sqlalchemy.orm import Session, undefer
from sqlalchemy.util.concurrency import await_only, in_greenlet

from src.db.courses.courses import Course
from src.db.imagepit_packages import (
    PackageClassification,
    PackageJob,
    PackageSettings,
    PackageVersion,
)
from src.db.organizations import Organization
from src.db.user_organizations import UserOrganization
from src.services.courses.transfer.package_assets import collect_assets
from src.services.courses.transfer.package_check import check_package
from src.services.courses.transfer.package_export import CourseSnapshot, collect_course
from src.services.courses.transfer.package_format import (
    PackageError,
    build_package,
    canonical,
    digest,
)

_PACKAGE_QUIET_SECONDS = 300


def _package_save_job(
    session: Session,
    version: PackageVersion,
    *,
    now: float,
    operation_id: str | None = None,
    arguments_sha256: str = "",
) -> None:
    version.status = "unsaved" if version.reason else "queued"
    job = PackageJob(
        org_id=version.org_id, operation_id=operation_id or str(uuid4()),
        kind="save", version=version.version, actor_id=version.actor_id,
        arguments_sha256=arguments_sha256, status=version.status, reason=version.reason,
        created_at=now, updated_at=now,
    )
    _event(job, "queued", now)
    if version.reason:
        _event(job, "unsaved", now, version.reason)
    session.add(job)


def _package_location_reason(settings: PackageSettings | None, classification: PackageClassification | None) -> str | None:
    if not settings or not settings.destination:
        return "destination_missing"
    if not classification or classification.category not in ("annual", "newhire"):
        return "classification_missing"
    if classification.category == "newhire" and classification.year is None:
        return "year_missing"
    return None


def _build_checked_snapshot(snapshot, version_id: str, revision: str, now: float):
    assets = collect_assets(snapshot.course, org_uuid=snapshot.org_uuid, metadata=snapshot.metadata)
    archive = build_package(
        snapshot.course, assets, org_uuid=snapshot.org_uuid, version=version_id, revision=revision,
        exported_at=datetime.fromtimestamp(now, UTC).isoformat(),
    )
    checked = check_package(archive, expected_sha256=digest(archive), org_uuid=snapshot.org_uuid)
    return archive, checked


_SNAPSHOT_ERRORS = (PackageError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError)


def _snapshot_reason(error):
    if isinstance(error, PackageError) and error.code in {"unsupported_asset", "external_asset"}:
        return "unsupported_asset"
    return "snapshot_unavailable"


def _build_snapshot(snapshot, version_id, revision, now):
    if in_greenlet():
        return await_only(asyncio.to_thread(_build_checked_snapshot, snapshot, version_id, revision, now))
    return _build_checked_snapshot(snapshot, version_id, revision, now)


def _candidate_data(snapshot):
    # Only the registry needed to resolve images is retained in the private candidate.
    # Course/translation rows are frozen at edit time, files at finalization.
    images = {uid: {"outline": {"images": (meta.get("outline") or {}).get("images", {})}}
              for uid, meta in snapshot.metadata.items() if meta.get("outline")}
    return canonical({"course": snapshot.course, "metadata": images})


def capture(
    session: Session,
    *,
    org_id: int,
    course_id: int,
    origin: str,
    now: float,
    actor_id: int | None = None,
    operation_id: str | None = None,
    arguments_sha256: str = "",
    deferred: bool = False,
) -> PackageVersion | None:
    """Pin the course and its assets before commit. A caller owns the transaction.

    A deferred edit only freezes the course rows. The package worker builds the
    version once the course has gone unedited for the quiet period.
    """
    manual = origin == "manual"
    if manual and not operation_id:
        raise ValueError("operation_id_required")
    session.flush()
    query = (
        select(Course.course_uuid, Course.name, Organization.org_uuid, PackageSettings)
        .join(Organization, Organization.id == Course.org_id)
        .outerjoin(PackageSettings, PackageSettings.org_id == Course.org_id)
        .where(Course.id == course_id, Course.org_id == org_id)
        .with_for_update(of=Course, key_share=True)
        .execution_options(populate_existing=True)
    )
    if not manual:
        query = query.where(Course.published.is_(True), PackageSettings.enabled.is_(True),
                            PackageSettings.scope == "published")
    source = session.execute(query).one_or_none()
    if source is None:
        return None
    course_uuid, course_name, org_uuid, settings = source
    versions = select(PackageVersion).where(
        PackageVersion.org_id == org_id, PackageVersion.course_uuid == course_uuid,
    )
    candidate = session.scalars(
        versions.where(PackageVersion.status == "candidate").with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    # A later edit can arrive before the periodic worker. Preserve the prior
    # candidate if its quiet period has already elapsed.
    if candidate is not None and candidate.ready_at <= now:
        candidate.status = "preparing"
        session.flush()
        candidate = None

    classification = session.scalars(
        select(PackageClassification).where(
            PackageClassification.org_id == org_id, PackageClassification.course_uuid == course_uuid,
        ).execution_options(populate_existing=True)
    ).one_or_none()
    reason = _package_location_reason(settings, classification)
    version_id = str(uuid4())
    revision = version_id
    payload = None
    sha256 = content_sha256 = ""
    try:
        snapshot = collect_course(session, org_id=org_id, course_id=course_id)
        revision = digest(canonical(snapshot.course))
        if deferred:
            payload = _candidate_data(snapshot)
            if candidate is not None and candidate.revision == revision:
                return None
        else:
            payload, checked = _build_snapshot(snapshot, version_id, revision, now)
            sha256 = checked.sha256
            content_sha256 = checked.manifest["content_sha256"]
    except _SNAPSHOT_ERRORS as error:
        reason = _snapshot_reason(error)

    # A missing entry recovered from Drive gets a new id irrespective of age.
    latest = session.scalars(
        versions.where(PackageVersion.status != "candidate")
        .order_by(PackageVersion.created_at.desc(), PackageVersion.id.desc()).limit(1)
    ).first()
    if candidate is not None:
        session.delete(candidate)
        session.flush()
    if not manual and content_sha256 and latest is not None and latest.content_sha256 == content_sha256:
        return None

    version = PackageVersion(
        org_id=org_id, org_uuid=org_uuid, course_uuid=course_uuid, course_name=course_name,
        version=version_id, revision=revision, created_at=now, origin=origin,
        category=classification.category if classification else None,
        year=classification.year if classification else None,
        destination=settings.destination if settings else None,
        generation=settings.generation if settings else 0,
        content_sha256=content_sha256, sha256=sha256, size=len(payload) if payload and not deferred else 0, payload=payload,
        status="candidate" if deferred else ("unsaved" if reason else "queued"), reason=reason,
        ready_at=now + _PACKAGE_QUIET_SECONDS if deferred else now, actor_id=actor_id if manual else None,
    )
    session.add(version)
    session.flush()
    if not deferred:
        _package_save_job(session, version, now=now, operation_id=operation_id, arguments_sha256=arguments_sha256)
    return version


def finalize_candidates(session: Session, *, now: float) -> int:
    """Build one due version per pass so materialization has bounded memory."""
    session.flush()
    version = session.scalars(
        select(PackageVersion).options(undefer(PackageVersion.payload))
        .where(PackageVersion.status.in_(("candidate", "preparing")), PackageVersion.ready_at <= now)
        .order_by(PackageVersion.ready_at, PackageVersion.id).limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).first()
    if version is None:
        return 0
    try:
        frozen = CourseSnapshot(org_uuid=version.org_uuid, **json.loads(version.payload))
        archive, checked = _build_snapshot(frozen, version.version, version.revision, version.created_at)
        version.content_sha256 = checked.manifest["content_sha256"]
        previous = session.scalar(select(PackageVersion.content_sha256).where(
            PackageVersion.org_id == version.org_id, PackageVersion.course_uuid == version.course_uuid,
            tuple_(PackageVersion.created_at, PackageVersion.id) < (version.created_at, version.id),
        ).order_by(PackageVersion.created_at.desc(), PackageVersion.id.desc()).limit(1))
        if version.content_sha256 == previous:
            session.delete(version)
            return 1
        version.payload, version.size, version.sha256 = archive, len(archive), checked.sha256
    except _SNAPSHOT_ERRORS as error:
        version.payload, version.reason = None, _snapshot_reason(error)
    _package_save_job(session, version, now=now)
    return 1


# Administrative commands. All surfaces use this transaction boundary.
VERIFY_SECONDS = 900
LEASE_SECONDS = 900


def destination_for(org_uuid):
    """Deployment assigns aliases. Neither a Drive ID nor an alias is a user input."""
    try:
        alias = json.loads(os.getenv("LEARNHOUSE_PACKAGE_DESTINATIONS", "{}")).get(org_uuid)
    except (ValueError, AttributeError):
        return None
    return alias if isinstance(alias, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", alias) else None


def _require(ok, detail, status=409):
    if not ok:
        raise HTTPException(status, detail)


async def _one(db, statement):
    return (await db.execute(statement.execution_options(populate_existing=True))).scalar_one_or_none()


async def _admin(db, org_id, actor):
    from src.security.rbac.constants import is_admin

    role = await _one(db, select(UserOrganization.role_id).where(
        UserOrganization.org_id == org_id, UserOrganization.user_id == actor))
    return is_admin(role)


async def authorize_packages(db, org_id, actor):
    from src.security.org_auth import enforce_org_mfa

    _require(await _admin(db, org_id, actor), "admin_required", 403)
    await enforce_org_mfa(actor, org_id, db)


async def _settings(db, org_id):
    return await _one(db, select(PackageSettings).where(PackageSettings.org_id == org_id))


async def _classification(db, org_id, course_uuid):
    return await _one(db, select(PackageClassification).where(
        PackageClassification.org_id == org_id, PackageClassification.course_uuid == course_uuid))


async def _job(db, org_id, key):
    return await _one(db, select(PackageJob).where(PackageJob.org_id == org_id, PackageJob.operation_id == key))


async def _version(db, org_id, key, *, payload=False):
    query = select(PackageVersion).where(PackageVersion.org_id == org_id, PackageVersion.version == key)
    if payload:
        query = query.options(undefer(PackageVersion.payload))
    version = await _one(db, query)
    _require(version is not None, "not_found", 404)
    return version


def operation_view(job):
    view = {key: getattr(job, key) for key in (
        "operation_id", "kind", "version", "status", "reason", "created_at", "updated_at",
        "expires_at", "draft_name", "course_uuid",
    )}
    public = {"enabled", "generation", "category", "year", "version", "counts", "review", "excluded",
              "published", "public", "operation_id", "restore_operation_id", "review_items"}
    view["summary"] = {key: value for key, value in (job.summary or {}).items() if key in public} or None
    return view


async def read_packages(db, org_id, actor, *, operation_id=None, before=None):
    await authorize_packages(db, org_id, actor)
    if operation_id:
        job = await _job(db, org_id, operation_id)
        _require(job and job.actor_id == actor, "not_found", 404)
        return operation_view(job)
    config = await _settings(db, org_id)
    uuid = await _one(db, select(Organization.org_uuid).where(Organization.id == org_id))
    destination = destination_for(uuid)
    needs_approval = bool(config and config.enabled and not await _admin(db, org_id, config.approved_by))
    courses = (await db.execute(select(Course.course_uuid, Course.name, Course.published,
        PackageClassification.category, PackageClassification.year).outerjoin(PackageClassification, and_(
            PackageClassification.org_id == org_id, PackageClassification.course_uuid == Course.course_uuid,
        )).where(Course.org_id == org_id).order_by(Course.name, Course.id))).mappings().all()
    query = select(PackageVersion, PackageJob.operation_id).outerjoin(PackageJob, and_(
        PackageJob.org_id == org_id, PackageJob.version == PackageVersion.version, PackageJob.kind == "save",
    )).where(PackageVersion.org_id == org_id).order_by(
        PackageVersion.created_at.desc(), PackageVersion.id.desc(),
    ).limit(51)
    if before:
        timestamp = await _one(db, select(PackageVersion.created_at).where(
            PackageVersion.org_id == org_id, PackageVersion.id == before,
        ))
        _require(timestamp is not None, "not_found", 404)
        query = query.where(tuple_(PackageVersion.created_at, PackageVersion.id) < (timestamp, before))
    rows = (await db.execute(query)).all()
    versions = [dict(operation_id=key, **{k: getattr(v, k) for k in (
        "version", "course_uuid", "course_name", "category", "year", "created_at", "origin", "size",
        "sha256", "status", "reason", "ready_at",
    )}) for v, key in rows[:50]]
    own = (await db.execute(select(PackageJob).where(
        PackageJob.org_id == org_id, PackageJob.actor_id == actor,
        PackageJob.kind.in_(("check", "restore"))).order_by(PackageJob.id.desc()).limit(30))).scalars()
    return {
        "settings": {"enabled": bool(config and config.enabled), "scope": "published",
                     "generation": config.generation if config else 0,
                     "destination_assigned": bool(destination), "needs_approval": needs_approval,
                     "destination_ready": bool(config and config.destination
                                               and config.destination == destination)},
        "courses": [dict(c) for c in courses], "versions": versions,
        "next_before": rows[49][0].id if len(rows) > 50 else None,
        "operations": [operation_view(j) for j in own],
    }


def _event(job, status, now, reason=None):
    job.updated_at, job.status, job.reason = now, status, reason
    job.events = [*job.events, {"at": now, "status": status, "reason": reason, "attempt": job.attempt}]
    if status != "running":
        job.lease = job.lease_until = None


def _check_signature(version, actor, name, generation):
    return digest(canonical([version.org_id, actor, version.version, version.sha256,
                             version.destination, generation, name, "private_draft"]))


async def _approved(db, job, version, config, now):
    prior = await _job(db, job.org_id, job.check_id)
    _require(prior and prior.kind == "check" and prior.status == "verified"
             and prior.actor_id == job.actor_id and prior.version == version.version
             and prior.expires_at > (job.created_at if job.created_at is not None else now)
             and prior.summary["restore_operation_id"] == job.operation_id
             and prior.summary["binding"] == _check_signature(
                 version, job.actor_id, job.draft_name, config.generation), "check_required")


async def _retry_save(db, job, config, key, now):
    old = await _job(db, job.org_id, key)
    _require(old and old.kind == "save", "not_found", 404)
    _require(old.status in ("unsaved", "failed"), "not_retryable")
    version = await _version(db, job.org_id, old.version, payload=True)
    _require(version.payload is not None, "snapshot_unavailable")
    _require(config and config.destination and config.destination == destination_for(version.org_uuid)
             and version.destination in (None, config.destination), "destination_changed")
    _require(old.actor_id is not None or config.enabled, "autosave_disabled")
    if not version.category or version.category == "newhire" and not version.year:
        label = await _classification(db, job.org_id, version.course_uuid)
        _require(label and (label.category != "newhire" or label.year), "classification_required")
        version.category, version.year = label.category, label.year
    version.destination, version.generation = config.destination, config.generation
    version.status, version.reason, version.ready_at = "queued", None, now
    old.attempt = 0
    _event(old, "queued", now)
    job.version, job.summary = old.version, {"operation_id": old.operation_id}


async def package_command(db, org_id, actor, action, values):
    """Reserve the request once. A conflicting actor or parameter set cannot adopt it."""
    await authorize_packages(db, org_id, actor)
    # Serialize command reservations without blocking foreign-key checks on new snapshots.
    uuid = await _one(db, select(Organization.org_uuid).where(Organization.id == org_id)
                      .with_for_update(key_share=True))
    now = time.time()
    key = values["operation_id"]
    signature = digest(canonical([action, org_id, actor, values]))
    existing = await _job(db, org_id, key)
    if existing:
        _require(existing.actor_id == actor and existing.arguments_sha256 == signature, "operation_conflict")
        return operation_view(existing)
    config = await _settings(db, org_id)
    job = PackageJob(org_id=org_id, operation_id=key, kind=action, actor_id=actor, arguments_sha256=signature,
                     created_at=now, updated_at=now, status="queued")
    if action in ("save", "classify"):
        uid = values["course_uuid"]
        course_id = await _one(db, select(Course.id).where(Course.org_id == org_id, Course.course_uuid == uid)
                               .with_for_update(key_share=True))
        _require(course_id is not None, "not_found", 404)
        if action == "save":
            await db.run_sync(capture, org_id=org_id, course_id=course_id, origin="manual", now=now,
                              operation_id=key, arguments_sha256=signature, actor_id=actor)
            await db.flush()
            job = await _job(db, org_id, key)
        else:
            label = await _classification(db, org_id, uid) or PackageClassification(org_id=org_id, course_uuid=uid)
            label.category, label.year = values["category"], values.get("year")
            _require((label.category == "newhire") == (label.year is not None), "invalid_year", 422)
            db.add(label)
            job.course_uuid = uid
            job.summary = {"category": label.category, "year": label.year}
    elif action == "settings":
        config = config or PackageSettings(org_id=org_id, generation=0)
        config.generation += 1
        config.enabled, config.approved_by, config.approved_at = values["enabled"], actor, now
        config.destination = destination_for(uuid)
        db.add(config)
        job.summary = {"enabled": config.enabled, "generation": config.generation}
    elif action == "retry":
        await _retry_save(db, job, config, values["target_operation_id"], now)
    else:
        version = await _version(db, org_id, values["version"])
        _require(version.status == "completed" and version.drive_file_id and version.sha256 == values["sha256"],
                 "version_changed")
        _require(config and config.destination and version.destination == config.destination
                 and config.destination == destination_for(uuid), "destination_changed")
        job.version, job.draft_name = version.version, values["draft_name"]
        job.summary = {"binding": _check_signature(version, actor, job.draft_name, config.generation)}
        if action == "restore":
            job.check_id = values["check_id"]
            await _approved(db, job, version, config, now)
    if action != "save":
        _event(job, "queued", now)
        if action not in ("check", "restore"):
            _event(job, "completed", now)
        db.add(job)
    result = operation_view(job)
    await db.commit()
    return result


async def _execution_guard(db, job, version, now):
    config = await _settings(db, job.org_id)
    if job.actor_id is None:
        _require(config and config.enabled and config.scope == "published", "autosave_disabled")
    actor = job.actor_id if job.actor_id is not None else config.approved_by
    _require(await _admin(db, job.org_id, actor), "permission_revoked", 403)
    _require(config and config.destination and config.destination == version.destination
             and version.destination == destination_for(version.org_uuid), "destination_changed")
    if job.kind == "save":
        _require(config.generation == version.generation, "settings_changed")
    else:
        _require(job.summary["binding"] == _check_signature(version, actor, job.draft_name, config.generation),
                 "check_required")
        if job.kind == "restore":
            await _approved(db, job, version, config, now)


async def _terminate(db, job, version, reason, now):
    _event(job, "failed", now, reason)
    if job.kind == "save":
        version.status, version.reason = "failed", reason
    await db.commit()


async def claim_transfer(db, *, now):
    """Acquire exactly one transfer. Expired workers cannot acknowledge a later lease."""
    job = await _one(db, select(PackageJob).where(or_(
        PackageJob.status == "queued",
        and_(PackageJob.status == "running", PackageJob.lease_until <= now),
    )).order_by(PackageJob.id).limit(1).with_for_update(skip_locked=True))
    if job is None:
        await db.rollback()
        return None
    version = await _version(db, job.org_id, job.version, payload=job.kind == "save")
    try:
        await _execution_guard(db, job, version, now)
        if job.kind == "save":
            _require(version.payload and digest(version.payload) == version.sha256, "snapshot_unavailable")
            version.status = "running"
    except HTTPException as exc:
        await _terminate(db, job, version, exc.detail, now)
        return {"rejected": True}
    job.attempt += 1
    job.lease, job.lease_until = str(uuid4()), now + LEASE_SECONDS
    _event(job, "running", now)
    ticket = {k: getattr(version, k) for k in (
        "org_id", "org_uuid", "course_uuid", "course_name", "version", "category", "year",
        "destination", "size", "sha256", "drive_file_id",
    )}
    ticket.update(operation_id=job.operation_id, kind=job.kind, lease=job.lease, lease_until=job.lease_until,
                  payload=version.payload if job.kind == "save" else None)
    await db.commit()
    return ticket


class _ReservedRestore:
    """The job is already locked by finish_transfer through the draft's commit."""

    def __init__(self, job, now):
        self.job, self.now = job, now

    async def lookup(self, operation_id):
        return None

    async def record(self, operation_id, arguments_sha256, course_uuid):
        _require((self.job.operation_id, self.job.arguments_sha256) == (operation_id, arguments_sha256),
                 "operation_conflict")
        self.job.course_uuid = course_uuid
        _event(self.job, "completed", self.now)


async def _locked_job(db, org_id, key, lease, now):
    job = await _one(db, select(PackageJob).where(PackageJob.org_id == org_id,
                     PackageJob.operation_id == key).with_for_update())
    _require(job and job.status == "running" and job.lease == lease and job.lease_until > now, "stale_result")
    return job


async def finish_transfer(db, *, org_id, operation_id, lease, now, sha256=None, file_id=None, raw=None, error=None):
    """Only the private worker calls this with a verified transfer receipt or exact download."""
    from src.services.courses.transfer.package_verify import restore_package

    job = await _locked_job(db, org_id, operation_id, lease, now)
    version = await _version(db, org_id, job.version)
    try:
        await _execution_guard(db, job, version, now)
        if error:
            raise PackageError(error if error in {
                "transfer_failed", "transfer_timeout", "storage_full", "permission_denied",
                "duplicate_file", "archive_mismatch", "scope_mismatch", "missing_file",
            } else "transfer_failed")
        _require(sha256 == version.sha256 and file_id, "archive_mismatch")
        if job.kind == "save":
            version.status, version.reason = "completed", None
            version.drive_file_id, version.payload = file_id, None
            _event(job, "completed", now)
        else:
            _require(raw and file_id == version.drive_file_id, "archive_mismatch")
            package = await asyncio.to_thread(check_package, raw, expected_sha256=version.sha256,
                                              org_uuid=version.org_uuid)
            _require((package.manifest["version"], package.manifest["course_uuid"])
                     == (version.version, version.course_uuid), "archive_mismatch")
            if job.kind == "restore":
                db.info["package_restore"] = True
                try:
                    await restore_package(db, package, org_id=org_id, user_id=job.actor_id, name=job.draft_name,
                                          operation_id=operation_id, arguments_sha256=job.arguments_sha256,
                                          ledger=_ReservedRestore(job, now))
                    return
                finally:
                    db.info.pop("package_restore", None)
            job.summary = {**job.summary, **package.summary, "restore_operation_id": str(uuid4())}
            job.expires_at = now + VERIFY_SECONDS
            _event(job, "verified", now)
        await db.commit()
    except (PackageError, HTTPException) as exc:
        reason = exc.code if isinstance(exc, PackageError) else exc.detail
        await db.rollback()
        job = await _locked_job(db, org_id, operation_id, lease, now)
        await _terminate(db, job, await _version(db, org_id, job.version), reason, now)
