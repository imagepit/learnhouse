"""Verify the persisted draft against the source before the single commit."""
from __future__ import annotations

from copy import deepcopy
from typing import Protocol

from sqlalchemy import select

from src.db.organizations import Organization
from src.services.courses.activities import code_blanks, java_zip

from .package_assets import ASSET_PREFIX, parse_reference
from .package_check import CheckedPackage, check_package
from .package_export import export_package
from .package_restore import _rewrite
from src.services.courses.translations.content import apply_segments
from .package_format import PackageError, canonical, digest


class RestoreLedger(Protocol):
    """The caller reserves the operation and scopes the ledger to the org and actor."""

    async def lookup(self, operation_id: str) -> tuple[str, str] | None: ...
    async def record(self, operation_id: str, arguments_sha256: str, course_uuid: str) -> None: ...


def _normalize(value, inverse, images):
    """Reverse identifiers, including the two URL spellings and translated task keys."""
    if isinstance(value, str):
        if value.startswith(ASSET_PREFIX):
            key, name = parse_reference(value)
            return (key, name.rpartition(".")[2])
        if value in inverse:
            return inverse[value]

        return value
    if isinstance(value, list):
        return [_normalize(child, inverse, images) for child in value]
    if isinstance(value, dict):
        if code_blanks.is_code_blanks(value) and "template" in value:
            value["template"] = code_blanks.MARKER.sub(
                lambda m: "{{" + inverse.get(m[1], m[1]) + "}}", value["template"])
        if value.get("type") == "blockImage":
            attrs = value["attrs"]
            block = attrs.get("blockObject") or {}
            if block.get("block_uuid") in images:
                attrs["packageImage"] = attrs.pop("blockObject")["content"]["file_id"]
        return {inverse.get(k, k): _normalize(v, inverse, images) for k, v in value.items()}
    return value


def _without_schedule(course):
    settings = course["drip_settings"]
    if settings is not None:
        settings.pop("start_date", None)
        settings.pop("notify_email", None)
        settings["anchor"] = "enrollment"
    for ch in course["chapters"]:
        rule = ch["drip_rule"]
        if rule:
            rule.pop("release_at", None)
            if rule.get("mode") == "date":
                rule["mode"] = "immediate"
        for act in ch["activities"]:
            if assignment := act["assignment"]:
                assignment["due_date"] = None
                assignment["ai_grading_mode"] = "OFF"
                if assignment["ungraded"]:
                    assignment["auto_grading"] = False
                for task in assignment["tasks"]:
                    if task["assignment_type"] == "CODE":
                        assignment["auto_grading"] = False
                        contents = task["contents"]
                        if code_blanks.is_code_blanks(contents):
                            normalized = code_blanks.validate_definition(contents, task["max_grade_value"])
                            contents.update({k: v for k, v in normalized.items()
                                             if k not in {"version", "version_salt"}})
                    if java_zip.is_java_zip(task["contents"]):
                        normalized = java_zip.validate_definition(task["contents"])
                        task["contents"].update({k: v for k, v in normalized.items() if k != "version"})
                if peer := assignment["peer_review"]:
                    peer["review_due_date"] = None


def verify_draft(package: CheckedPackage, draft: CheckedPackage, ids: dict[str, str], name: str):
    """Compare the *re-read* DB and files, not just the rows prepared for insertion."""
    source, target = deepcopy(package.course), deepcopy(draft.course)
    if (source["course_uuid"] == target["course_uuid"] or target["public"] or target["published"]
            or draft.assets.keys() != package.assets.keys() or target["name"] != name):
        raise PackageError("draft_mismatch")
    inverse = {v: k[-1] if isinstance(k, tuple) else k for k, v in ids.items()}
    source = _rewrite(source, ids)
    source.update(name=name, published=False, public=False, slug=target["slug"])
    for lang in (source["translations"] or {}).get("languages", []):
        lang["slug"] = None
    _without_schedule(source)
    settings = target["drip_settings"] or {}
    if settings.get("start_date") or settings.get("notify_email"):
        raise PackageError("draft_mismatch", "drip_settings")
    settings.pop("start_date", None)
    settings.pop("notify_email", None)
    images = set()
    for chapter in target["chapters"]:
        rule = chapter["drip_rule"] or {}
        if rule.pop("release_at", None):
            raise PackageError("draft_mismatch", "drip_rule")
        for activity in chapter["activities"]:
            for block in activity["blocks"]:
                if block["block_uuid"] not in inverse and block["block_type"] == "BLOCK_IMAGE":
                    images.add(block["block_uuid"])
            activity["blocks"] = [b for b in activity["blocks"] if b["block_uuid"] not in images]
    # Equivalent media may collapse to one block during restore. Compare the
    # translated documents, regardless of which compact representation was used.
    for snapshot in (source, target):
        translated = (snapshot["translations"] or {}).get("activities", {})
        for chapter in snapshot["chapters"]:
            for activity in chapter["activities"]:
                uid = activity["activity_uuid"]
                for entry in translated.get(inverse.get(uid, uid) if snapshot is source else uid, {}).values():
                    if "segments" in entry:
                        entry["content"], _ = apply_segments(activity["content"], entry.pop("segments"))
    expected = _normalize(source, inverse, set())
    actual = _normalize(target, inverse, images)
    if canonical(expected) != canonical(actual):
        raise PackageError("draft_mismatch", "course")


async def restore_package(db, package: CheckedPackage, *, org_id: int, user_id: int, name: str,
                          operation_id: str, arguments_sha256: str, ledger: RestoreLedger) -> str:
    """Use a dedicated transaction for the reservation, draft and result."""
    from .package_restore import create_draft, remove_draft_files

    files, ids = [], {}
    committing = False
    try:
        org_uuid = (await db.execute(select(Organization.org_uuid).where(Organization.id == org_id))).scalar()
        if org_uuid != package.manifest["org_uuid"]:
            raise PackageError("organization_mismatch")
        if not operation_id or not arguments_sha256 or not name.strip():
            raise PackageError("invalid_operation")
        previous = await ledger.lookup(operation_id)
        if previous:
            if previous[0] != arguments_sha256:
                raise PackageError("operation_conflict")
            return previous[1]
        course = await create_draft(db, package, org_id=org_id, user_id=user_id, name=name, ids=ids, files=files)
        raw = await export_package(db, org_id=org_id, course_id=course.id,
                                   version=package.manifest["version"], revision=package.manifest["revision"],
                                   exported_at=package.manifest["exported_at"])
        draft = check_package(raw, org_uuid=org_uuid, expected_sha256=digest(raw))
        verify_draft(package, draft, ids, name)
        result = course.course_uuid
        await ledger.record(operation_id, arguments_sha256, result)
        await db.flush()
        committing = True
        await db.commit()
        return result
    except BaseException:
        await db.rollback()
        # A disconnected COMMIT may have succeeded. Never delete a live course's
        # assets if the outcome is ambiguous. The ledger resolves a retry.
        if not committing:
            await remove_draft_files(files)
        raise
