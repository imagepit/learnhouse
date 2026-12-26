"""Personal OAuth access to the organization-admin course package ledger."""

import time
from datetime import UTC, datetime
from typing import ClassVar, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlmodel import select

from src.db.courses.courses import Course
from src.db.imagepit_packages import PackageJob, PackageVersion
from src.db.mcp_oauth import MCPOAuthGrant
from src.db.users import PublicUser
from src.routers.courses.imagepit_packages import (
    Check,
    Classification,
    Command,
    Key,
    Resource,
    Restore,
    Retry,
    Save,
    Settings,
)
from src.security.mcp_auth import principal_from_request
from src.security.rbac import AccessAction
from src.services.ai.tools import refs
from src.services.ai.tools.base import ActionTier, ToolContext, ToolDenied, ToolSpec, require_approval
from src.services.courses import package_jobs as jobs
from src.services.courses.transfer.package_format import canonical, digest
from src.services.mcp.access import mcp_enabled_for_org
from src.services.mcp.oauth import SCOPE_ADMIN, _grant_user_still_valid


class ListPackages(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str | None = Field(None, min_length=1, max_length=150, description="Course name contains this text.")
    course_uuid: Resource | None = None
    category: Literal["annual", "newhire"] | None = None
    year: int | None = Field(None, strict=True, ge=1900, le=9999)
    before: int | None = Field(None, strict=True, ge=1, description="Use next_before from the previous page.")


class CheckPackage(Check):
    action: ClassVar[str] = "check"


class RestorePackage(Restore):
    action: ClassVar[str] = "restore"


class SetSettings(Settings):
    action: ClassVar[str] = "settings"


class ClassifyCourse(Classification):
    action: ClassVar[str] = "classify"

    @model_validator(mode="after")
    def check_year(self):
        if (self.category == "newhire") != (self.year is not None):
            raise ValueError("Supply a year for new-hire courses only.")
        return self


class SavePackage(Save):
    action: ClassVar[str] = "save"


class RetrySave(Retry):
    action: ClassVar[str] = "retry"
    version: Key


async def _authorize(ctx: ToolContext) -> None:
    principal = principal_from_request(ctx.request)
    if (
        ctx.surface != "mcp"
        or principal is None
        or principal.kind != "oauth"
        or not principal.can_admin
        or not principal.grant_uuid
        or not isinstance(principal.user, PublicUser)
        or not isinstance(ctx.user, PublicUser)
        or principal.user.id != ctx.user.id
        or principal.org_id != ctx.org.id
    ):
        raise HTTPException(403, "A personal OAuth connection with mcp:admin is required.")

    db = ctx.db_session
    if not await mcp_enabled_for_org(ctx.org.id, db):
        raise HTTPException(403, "MCP is disabled for this organization.")
    # The authentication middleware can reuse a cached principal. Read the active
    # grant and the exact Admin role again before accepting package operations.
    grant = await jobs._one(db, select(MCPOAuthGrant).where(
        MCPOAuthGrant.grant_uuid == principal.grant_uuid,
        MCPOAuthGrant.org_id == ctx.org.id,
        MCPOAuthGrant.user_id == ctx.user.id,
        MCPOAuthGrant.revoked_at.is_(None),
    ))
    if grant is None or SCOPE_ADMIN not in grant.scope.split() or not await _grant_user_still_valid(grant, db):
        raise HTTPException(403, "The organization's OAuth grant is no longer valid.")
    await jobs.authorize_packages(db, ctx.org.id, ctx.user.id)


async def approval_target(db, org_id, version):
    # Do not trust a title or timestamp supplied by the tool caller.
    row = await jobs._version(db, org_id, version)
    saved = datetime.fromtimestamp(row.created_at, UTC).isoformat(timespec="seconds")
    category = row.category or "unclassified"
    if row.year:
        category += f" {row.year}"
    title = " ".join(row.course_name.split())
    return {"kind": "course package", "uuid": version,
            "name": f"{title} · {saved} · {category} · {version}"}


def _command_values(params):
    # Retry confirms the exact version of its immutable target job. The Web
    # reservation stores the target's operation ID as the retry argument.
    exclude = {"version"} if isinstance(params, RetrySave) else set()
    return params.model_dump(exclude=exclude)


async def _validate_selection(ctx: ToolContext, params: RestorePackage):
    org_id, db = ctx.org.id, ctx.db_session
    version = await jobs._version(db, org_id, params.version)
    if version.status != "completed" or not version.drive_file_id or version.sha256 != params.sha256:
        raise HTTPException(409, "version_changed")
    config = await jobs._settings(db, org_id)
    if not config or not config.destination or config.destination != version.destination or (
        config.destination != jobs.destination_for(ctx.org.org_uuid)
    ):
        raise HTTPException(409, "destination_changed")
    request = PackageJob(
        org_id=org_id, actor_id=ctx.user.id, check_id=params.check_id,
        operation_id=params.operation_id, draft_name=params.draft_name,
    )
    await jobs._approved(db, request, version, config, time.time())


async def _validate_command(ctx: ToolContext, params: BaseModel):
    if not isinstance(params, (RestorePackage, SetSettings, ClassifyCourse, SavePackage, RetrySave)):
        return
    db, org_id, actor = ctx.db_session, ctx.org.id, ctx.user.id
    if isinstance(params, RetrySave):
        target = await jobs._job(db, org_id, params.target_operation_id)
        if not target or target.kind != "save" or target.version != params.version:
            raise HTTPException(404, "not_found")
    existing = await jobs._job(db, org_id, params.operation_id)
    if existing is not None:
        signature = digest(canonical([params.action, org_id, actor, _command_values(params)]))
        if existing.actor_id != actor or existing.arguments_sha256 != signature:
            raise HTTPException(409, "operation_conflict")
        if not ctx.approved:
            raise ToolDenied("package_operation_exists", "This operation has already been accepted.")
        return
    if isinstance(params, RestorePackage):
        await _validate_selection(ctx, params)
    elif isinstance(params, (ClassifyCourse, SavePackage)):
        course = await jobs._one(db, select(Course.id).where(
            Course.org_id == org_id, Course.course_uuid == params.course_uuid,
        ))
        if course is None:
            raise HTTPException(404, "not_found")
    elif isinstance(params, RetrySave) and target.status not in ("unsaved", "failed"):
        raise HTTPException(409, "not_retryable")


async def _preflight(ctx: ToolContext, params: BaseModel) -> str | None:
    try:
        await _authorize(ctx)
        await _validate_command(ctx, params)
    except HTTPException as error:
        if error.status_code in (404, 409):
            code = "package_check_required" if error.detail == "check_required" else "package_target_changed"
            raise ToolDenied(code, error.detail) from None
        return error.detail if isinstance(error.detail, str) else "Organization access denied."
    return None


def _pick(row: dict, keys: tuple[str, ...]) -> dict:
    return {key: row[key] for key in keys if key in row}


async def _list_packages(ctx: ToolContext, params: ListPackages):
    catalog = await jobs.read_packages(ctx.db_session, ctx.org.id, ctx.user.id, before=params.before)
    query = params.query.strip().casefold() if params.query else ""

    def matches(row, name_key):
        return (
            (params.course_uuid is None or row["course_uuid"] == params.course_uuid)
            and (params.category is None or row["category"] == params.category)
            and (params.year is None or row["year"] == params.year)
            and query in row[name_key].casefold()
        )

    versions = [
        _pick(row, ("version", "course_uuid", "course_name", "category", "year", "created_at", "origin",
                    "sha256", "status", "reason", "operation_id"))
        for row in catalog["versions"] if matches(row, "course_name")
    ]
    courses = [row for row in catalog["courses"] if matches(row, "name")] if params.before is None else []
    return {
        "versions": versions,
        "next_before": catalog["next_before"],
        "selection_required": len(versions) > 1 or catalog["next_before"] is not None,
        "courses": [_pick(row, ("course_uuid", "name", "category", "year")) for row in courses[:50]],
        "courses_truncated": len(courses) > 50,
        "settings": _pick(catalog["settings"], ("enabled", "scope", "destination_ready", "destination_assigned", "needs_approval")),
    }


_CHECK_COUNTS = ("chapters", "activities", "assignments", "tasks", "required", "assets", "languages")
_REVIEW_FIELDS = ("calendar", "deadlines", "groups", "external_grading", "notifications", "sync", "publication",
                  "auto_grading", "ai_grading")
_EXCLUDED_FIELDS = ("enrollments", "progress", "submissions", "grades", "credentials", "permissions")
_SUMMARY_KEYS = {
    "settings": ("enabled", "generation"),
    "classify": ("category", "year"),
    "retry": ("operation_id",),
    "check": ("restore_operation_id", "published", "public"),
}


def _verification_summary(checked: dict) -> dict:
    counts = checked.get("counts", {})
    return {
        "counts": {key: counts[key] for key in _CHECK_COUNTS if type(counts.get(key)) is int},
        "review": [key for key in _REVIEW_FIELDS if key in checked.get("review", ())],
        "review_items": [
            {"setting": item["setting"], **{field: item[field] for field in ("chapter", "activity")
                                             if type(item.get(field)) is int and item[field] > 0}}
            for item in checked.get("review_items", ()) if isinstance(item, dict)
            and item.get("setting") in _REVIEW_FIELDS
        ],
        "excluded": [key for key in _EXCLUDED_FIELDS if key in checked.get("excluded", ())],
    }


async def _operation_result(ctx: ToolContext, row: dict) -> dict:
    result = _pick(row, ("operation_id", "kind", "version", "status", "reason", "expires_at",
                         "draft_name", "course_uuid"))
    kind = row["kind"]
    summary = _pick(row["summary"] or {}, _SUMMARY_KEYS.get(kind, ()))
    if kind == "retry":
        # The command only acknowledges reservation. Follow the org-scoped version
        # under the caller's retry ID even when the save has no personal actor.
        version = await jobs._version(ctx.db_session, ctx.org.id, row["version"])
        result.update(status=version.status, reason=version.reason)
        summary["request_status"] = row["status"]
    if kind == "check" and row["status"] == "verified":
        result["expired"] = row["expires_at"] <= time.time()
        if result["expired"]:
            result["status"] = "expired"
            summary.pop("restore_operation_id", None)
        summary.update(_verification_summary(row["summary"] or {}))
        result["sha256"] = await jobs._one(ctx.db_session, select(PackageVersion.sha256).where(
            PackageVersion.org_id == ctx.org.id, PackageVersion.version == row["version"],
        ))
        # The check reports the source visibility. The destination is always private.
        summary["restore_visibility"] = "private_draft"
    if kind == "restore" and row["status"] == "completed" and row["course_uuid"]:
        summary.update(published=False, public=False)
        restore = await jobs._job(ctx.db_session, ctx.org.id, row["operation_id"])
        if restore and restore.check_id:
            checked = await jobs._job(ctx.db_session, ctx.org.id, restore.check_id)
            if checked and checked.actor_id == ctx.user.id and checked.kind == "check":
                summary.update(_verification_summary(checked.summary or {}))
        result["course_url"] = await refs.web_url(ctx, "course_editor", course=row["course_uuid"])
    if summary:
        result["summary"] = summary
    return result


async def _get_operation(ctx: ToolContext, params: Command):
    row = await jobs.read_packages(ctx.db_session, ctx.org.id, ctx.user.id, operation_id=params.operation_id)
    return await _operation_result(ctx, row)


async def _run_command(ctx: ToolContext, params):
    if not isinstance(params, CheckPackage):
        require_approval(ctx, "This operation needs the member's approval in LearnHouse.", person=True)
    row = await jobs.package_command(ctx.db_session, ctx.org.id, ctx.user.id, params.action, _command_values(params))
    return await _operation_result(ctx, row)


def _summarize(params):
    if isinstance(params, RestorePackage):
        action = (
            f'From verified version {params.version} (SHA-256 {params.sha256}, check {params.check_id}), '
            f'create a private, unpublished draft named "{params.draft_name}"'
        )
    elif isinstance(params, SetSettings):
        action = f'{"Enable" if params.enabled else "Disable"} automatic saving for published courses'
    elif isinstance(params, ClassifyCourse):
        year = f" ({params.year})" if params.year is not None else ""
        action = f"Set the package classification for {params.course_uuid} to {params.category}{year}"
    elif isinstance(params, RetrySave):
        action = f"Retry saving version {params.version} from operation {params.target_operation_id}"
    else:
        action = f"Save the current teaching materials from course {params.course_uuid}"
    return f"{action}. Operation {params.operation_id}"


def _tool(name, description, model, execute, *, approval=False):
    return ToolSpec(
        name=name,
        description=description,
        params_model=model,
        tier=ActionTier.EDIT if approval else ActionTier.READ,
        rights_bucket=None,
        access_action=AccessAction.UPDATE if approval else AccessAction.READ,
        execute=execute,
        preflight=_preflight,
        access="admin",
        api_tokens=False,
        approval=approval,
        idempotent=True,
        summarize=_summarize if approval else None,
    )


SPECS = [
    _tool(
        "list_course_packages",
        "Find archived versions of course teaching materials, courses, and autosave status. "
        "Follow next_before for more versions, even if the filtered page is empty. When multiple "
        "versions match, present the candidates and ask the user to choose the exact version.",
        ListPackages, _list_packages,
    ),
    _tool(
        "get_course_package_operation",
        "Look up the current status and result of your operation from MCP or the admin Web UI, "
        "including a verification expiry or the completed private draft link. If a call lost its "
        "response, look up the same operation_id before requesting approval again.",
        Command, _get_operation,
    ),
    _tool(
        "check_course_package",
        "Verify the exact selected version and its SHA-256 for the specified private draft name. "
        "Queues verification without creating a course. Pass a new UUID as operation_id, then "
        "poll get_course_package_operation for its status and the reserved restore_operation_id.",
        CheckPackage, _run_command,
    ),
    _tool(
        "restore_course_package",
        "Create a private, unpublished course draft. Use the exact verified version, SHA-256, draft "
        "name, check_id, and reserved restore_operation_id from the check (as operation_id here). "
        "If a response is lost, use get_course_package_operation with the same operation_id.",
        RestorePackage, _run_command, approval=True,
    ),
    _tool(
        "set_course_package_settings",
        "Enable or disable autosave of published courses. Pass a new UUID as operation_id.",
        SetSettings, _run_command, approval=True,
    ),
    _tool(
        "classify_course_package",
        "Classify a course for package storage as annual or newhire. Supply a year for newhire "
        "only and pass a new UUID as operation_id.",
        ClassifyCourse, _run_command, approval=True,
    ),
    _tool(
        "save_course_package",
        "Save a version of the current course teaching materials. Pass the exact course_uuid and "
        "a new UUID as operation_id, then poll get_course_package_operation.",
        SavePackage, _run_command, approval=True,
    ),
    _tool(
        "retry_course_package_save",
        "Retry transferring a failed or unsaved version from its original save job. Pass the target "
        "operation ID, exact version, and a new UUID as operation_id. Poll get_course_package_operation "
        "with this new retry ID for the save status, or find the same version in list_course_packages.",
        RetrySave, _run_command, approval=True,
    ),
]
