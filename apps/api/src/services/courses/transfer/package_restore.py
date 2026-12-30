"""Stage a private teaching package as a separate, unpublished course."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException
from pydantic import ValidationError
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity
from src.db.courses.assignments import (
    AIGradingModeEnum, Assignment, AssignmentCreate, AssignmentTask, AssignmentTaskCreate, AssignmentTaskTypeEnum,
)
from src.db.courses.blocks import Block
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.courses.drip import ChapterDripRule, CourseDripSettings
from src.db.courses.peer_reviews import AssignmentPeerReviewSettings, PeerReviewSettingsUpdate
from src.db.courses.translations import ActivityTranslation, ChapterTranslation, CourseTranslation
from src.db.organizations import Organization
from src.db.resource_authors import ResourceAuthor, ResourceAuthorshipEnum, ResourceAuthorshipStatusEnum
from src.services.courses.activities import code_blanks, java_zip
from src.services.courses.activities.assignments import _validate_assignment_markdown, _validate_question_markdown
from src.services.courses.activities.peer_review import _check_samples
from src.services.courses.imagepit_completion import stage_policy
from src.services.courses.translations.content import apply_segments, translation_report_ok
from src.services.courses.translations.service import activity_hash, chapter_hash, course_hash, utcnow

from . import package_export as schema
from . import storage_utils
from .package_assets import (
    ACTIVITY_DIR, BLOCK_DIR, DIAGRAM_NAME, _MEDIA_NODES, assignment_texts, component, markdown_images, parse_reference,
)
from .package_check import CheckedPackage
from .package_format import PackageError

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_URL_ORIGIN = r"(?P<origin>(?:(?:https?:)?//[^/\s<>\x22\x27()[\]]+)?(?:/orgs/[^/\s]+)?)"
_RESOURCE_FIELDS = {"course_uuid", "chapter_uuid", "activity_uuid", "assignment_uuid", "assignment_task_uuid", "block_uuid"}
_ORIGIN_FIELDS = {"outlineAttachmentId", "outlineDocumentId", "documentId"}


def _new_id(ids: dict, old: str | tuple, prefix: str = "") -> str:
    if old not in ids:
        ids[old] = f"{prefix}_{uuid4()}" if prefix else str(uuid4())
    return ids[old]


def _assign_ids(course: dict, ids: dict[str, str]) -> None:
    _new_id(ids, course["course_uuid"], "course")
    for chapter in course["chapters"]:
        _new_id(ids, chapter["chapter_uuid"], "chapter")
        for activity in chapter["activities"]:
            _new_id(ids, activity["activity_uuid"], "activity")
            for block in activity["blocks"]:
                _new_id(ids, block["block_uuid"], "block")
            if assignment := activity["assignment"]:
                _new_id(ids, assignment["assignment_uuid"], "assignment")
                for task in assignment["tasks"]:
                    _new_id(ids, task["assignment_task_uuid"], "assignmenttask")


def _rewrite(course: dict, ids: dict[str, str]) -> dict:
    """Copy the snapshot and relocate links in editor attrs and authored text."""
    source = course["course_uuid"]
    aliases = [source, source.removeprefix("course_"), course["slug"]]
    aliases.extend(lang.get("slug") for lang in (course["translations"] or {}).get("languages", []))
    aliases = "|".join(re.escape(alias) for alias in aliases if alias)
    links = re.compile(
        rf"{_URL_ORIGIN}/course/(?P<alias>{aliases})(?![\w-])"
        rf"(?:/activity/(?P<activity>(?:activity_)?{_UUID})(?![\w-]))?",
        re.IGNORECASE,
    )
    path = f"/course/{ids[source].removeprefix('course_')}"

    def link(match: re.Match) -> str:
        origin = match["origin"]
        # An absolute link with a common slug may be on another teaching site.
        if "//" in origin and match["alias"].lower().removeprefix("course_") != source.lower().removeprefix("course_"):
            return match[0]
        activity = match["activity"]
        if activity is None:
            return origin + path
        mapped_activity = ids.get(f"activity_{activity.lower().removeprefix('activity_')}")
        if mapped_activity is None:
            return match[0]
        return f"{origin}{path}/activity/{mapped_activity.removeprefix('activity_')}"

    def copy(value):
        if isinstance(value, str):
            return links.sub(link, value)
        if isinstance(value, list):
            return [copy(child) for child in value]
        if isinstance(value, dict):
            return {
                key: ids.get(child, child) if key in _RESOURCE_FIELDS and isinstance(child, str) else copy(child)
                for key, child in value.items() if key not in _ORIGIN_FIELDS
            }
        return value

    return copy(course)


def _local_path(key: str) -> Path:
    path = Path(key)
    if path.absolute() != path.resolve():
        raise OSError("Unsafe draft storage path")
    return path


class _DraftAssets:
    def __init__(self, assets: dict[str, bytes]):
        self.assets = assets
        self.keys: dict[str, str] = {}

    def file(self, reference: str | None, directory: str) -> str | None:
        if not reference:
            return reference
        digest, name = parse_reference(reference)
        key = f"{directory}/{name}"
        if self.keys.setdefault(key, digest) != digest:
            raise PackageError("duplicate_asset_name", "assets")
        return name

    def block(self, block: dict, activity_root: str) -> None:
        folder = BLOCK_DIR[block["block_type"]]
        content = block["content"]
        root = f"{activity_root}/dynamic/blocks/{folder}/{block['block_uuid']}"
        name = self.file(content["file_id"], root)
        file_id, _, extension = name.rpartition(".")
        if not file_id or not extension:
            raise PackageError("invalid_asset", "block")
        content.update(file_id=file_id, file_format=extension)

    def write(self, files: list[str]) -> None:
        try:
            if storage_utils.is_s3_enabled():
                client, bucket = storage_utils.get_storage_client(), storage_utils.get_s3_bucket_name()
                for key, digest in self.keys.items():
                    marker = uuid4().hex
                    try:
                        client.put_object(Bucket=bucket, Key=key, Body=self.assets[digest], IfNoneMatch="*",
                                          Metadata={"restore": marker}, ContentType=storage_utils._mime_type_for_key(key))
                    except (OSError, BotoCoreError, ClientError):
                        # A timed-out PUT may have succeeded. Only reclaim our own object.
                        info = client.head_object(Bucket=bucket, Key=key)
                        if info.get("Metadata", {}).get("restore") == marker:
                            files.append(key)
                        raise
                    files.append(key)
            else:
                for key, digest in self.keys.items():
                    path = _local_path(key)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as stream:
                        files.append(key)
                        stream.write(self.assets[digest])
        except (OSError, BotoCoreError, ClientError):
            raise PackageError("storage_write_failed", "assets") from None


def _remove_files(files: list[str]) -> None:
    client = storage_utils.get_storage_client() if storage_utils.is_s3_enabled() else None
    failed = False
    for key in files:
        try:
            if client is None:
                _local_path(key).unlink(missing_ok=True)
            else:
                client.delete_object(Bucket=storage_utils.get_s3_bucket_name(), Key=key)
        except (OSError, BotoCoreError, ClientError):
            failed = True
    if failed:
        raise PackageError("storage_cleanup_failed", "assets")


async def remove_draft_files(files: list[str]) -> None:
    """Remove only the keys recorded for this restore attempt."""
    await asyncio.to_thread(_remove_files, list(files))


async def _write_files(assets: _DraftAssets, files: list[str]) -> None:
    writer = asyncio.create_task(asyncio.to_thread(assets.write, files))
    try:
        await asyncio.shield(writer)
    except asyncio.CancelledError:
        # The caller may delete the recorded objects as soon as we return.
        await asyncio.gather(writer, return_exceptions=True)
        raise


def _restore_markdown(text: str, assets: _DraftAssets, root: str) -> str:
    for reference in set(markdown_images(text)):
        digest, name = parse_reference(reference)
        folder = "block" if DIAGRAM_NAME.fullmatch(name) else "inline"
        directory = f"{root}/dynamic/blocks/imageBlock/{folder}_{digest}"
        text = text.replace(reference, f"/{directory}/{assets.file(reference, directory)}")
    return text


def _restore_media(value, assets: _DraftAssets, blocks: dict, images: dict, root: str, activity_uuid: str):
    if isinstance(value, list):
        for child in value:
            _restore_media(child, assets, blocks, images, root, activity_uuid)
    elif isinstance(value, dict):
        if reference := value.get("sqliteDbPath"):
            digest, _ = parse_reference(reference)
            directory = f"{root}/dynamic/blocks/codePlayground/db_{digest}"
            filename = assets.file(reference, directory)
            value["sqliteDbPath"] = f"{directory}/{filename}".removeprefix("content/")
        if value.get("type") == "blockRichMarkdown":
            attrs = value.get("attrs") or {}
            if isinstance(attrs.get("source"), str):
                attrs["source"] = _restore_markdown(attrs["source"], assets, root)
        if value.get("type") in _MEDIA_NODES:
            attrs = value["attrs"]
            if reference := attrs.pop("packageImage", None):
                if reference not in images:
                    new = {
                        "block_uuid": f"block_{uuid4()}",
                        "block_type": "BLOCK_IMAGE",
                        "content": {"file_id": reference, "activity_uuid": activity_uuid},
                    }
                    assets.block(new, root)
                    blocks[new["block_uuid"]] = new
                    images[reference] = new
                attrs["blockObject"] = images[reference]
            else:
                uuid = attrs["blockObject"]["block_uuid"]
                attrs["blockObject"] = blocks[uuid]
        for child in value.values():
            _restore_media(child, assets, blocks, images, root, activity_uuid)


def _task_contents(task: dict, ids: dict) -> None:
    content = task["contents"]
    kind = task["assignment_type"]
    scope = task["assignment_task_uuid"]
    _validate_assignment_markdown(task["description"], task["description_format"])
    _validate_question_markdown(content)
    if kind in (AssignmentTaskTypeEnum.QUIZ, AssignmentTaskTypeEnum.FORM):
        key, id_key = ("options", "optionUUID") if kind == AssignmentTaskTypeEnum.QUIZ else ("blanks", "blankUUID")
        for question in content.get("questions", []):
            question_key = question["questionUUID"]
            question["questionUUID"] = _new_id(ids, (scope, "question", question_key))
            for option in question.get(key, []):
                option[id_key] = _new_id(ids, (scope, id_key, question_key, option[id_key]))
    if code_blanks.is_code_blanks(content):
        if kind != AssignmentTaskTypeEnum.CODE:
            raise PackageError("invalid_definition", "assignment.tasks")
        # Validate old markers before substituting them. The new names must
        # also fit the code blank syntax, which is limited to 32 characters.
        code_blanks.validate_definition(content, task["max_grade_value"])
        for blank in content["blanks"]:
            old = (scope, "blank", blank["id"])
            if old not in ids:
                ids[old] = f"b{uuid4().hex[:31]}"
            blank["id"] = ids[old]
        content["template"] = code_blanks.MARKER.sub(lambda mark: "{{" + ids[(scope, "blank", mark[1])] + "}}", content["template"])
        for test in content["test_cases"]:
            test["id"] = _new_id(ids, (scope, "test", test["id"]))
        content.update(code_blanks.validate_definition(content, task["max_grade_value"]))
    if java_zip.is_java_zip(content):
        if kind != AssignmentTaskTypeEnum.FILE_SUBMISSION:
            raise PackageError("invalid_definition", "assignment.tasks")
        content.update(java_zip.validate_definition(content))


def _peer_settings(peer: dict, ids: dict[str, str]) -> dict:
    peer["review_due_date"] = None
    PeerReviewSettingsUpdate.model_validate(peer)
    _check_samples(peer["calibration_samples"], peer["rubric"])
    for criterion in peer["rubric"]:
        criterion["id"] = _new_id(ids, criterion["id"])
        for level in criterion["levels"]:
            level["id"] = _new_id(ids, level["id"])
    for sample in peer["calibration_samples"]:
        sample["id"] = _new_id(ids, sample["id"])
        sample["scores"] = {ids[key]: ids[value] for key, value in sample.get("scores", {}).items()}
    return peer


async def _restore_assignment(db, data: dict, parent: dict, stamp: dict, root: str, assets: _DraftAssets, ids: dict):
    fields = schema._pick(data, schema._ASSIGNMENT)
    assignment_uuid = fields.pop("assignment_uuid")
    root = f"{root}/assignments/{assignment_uuid}"
    fields["solution_file"] = assets.file(fields["solution_file"], f"{root}/solution")
    fields["due_date"] = None
    fields["ai_grading_mode"] = AIGradingModeEnum.OFF
    if fields["ungraded"] or any(task["assignment_type"] == AssignmentTaskTypeEnum.CODE for task in data["tasks"]):
        fields["auto_grading"] = False
    if fields["ai_grading_task_instructions"] is not None:
        fields["ai_grading_task_instructions"] = {ids[key]: value for key, value in fields["ai_grading_task_instructions"].items()}
    definition = AssignmentCreate.model_validate(fields | parent)
    _validate_assignment_markdown(definition.description, definition.description_format)
    _validate_assignment_markdown(definition.solution, definition.solution_format)
    assignment = Assignment(**definition.model_dump(exclude=set(parent)), **parent,
                            assignment_uuid=assignment_uuid, **stamp)
    db.add(assignment)
    await db.flush()

    for task in data["tasks"]:
        _task_contents(task, ids)
        uuid = task["assignment_task_uuid"]
        task["reference_file"] = assets.file(task["reference_file"], f"{root}/tasks/{uuid}")
        definition = AssignmentTaskCreate.model_validate(task | parent)
        db.add(AssignmentTask(**definition.model_dump(exclude=set(parent)), **parent, assignment_task_uuid=uuid,
                              assignment_id=assignment.id, order=task["order"], **stamp))
    if peer := data["peer_review"]:
        db.add(AssignmentPeerReviewSettings(assignment_id=assignment.id, org_id=assignment.org_id,
                                            **_peer_settings(peer, ids), **stamp))


def _activity_translation(entry: dict, activity: Activity, parent: dict, ids: dict, user_id: int, now: datetime):
    content = entry.get("content")
    if "segments" in entry:
        content, report = apply_segments(activity.content, entry["segments"])
        if not translation_report_ok(report):
            raise PackageError("invalid_definition", "translations.activities.segments")
    extra = entry["extra"]
    if extra is not None and "tasks" in extra:
        extra["tasks"] = {ids[key]: value for key, value in extra["tasks"].items()}
    return ActivityTranslation(**schema._pick(entry, ("name", "status", "translated_by")), **parent,
                               content=content, extra=extra, source_version=activity.current_version,
                               source_hash=activity_hash(activity), created_at=now, updated_at=now, updated_by_id=user_id)


async def _restore_activity(db, data: dict, parent: dict, stamp: dict, root: str, assets: _DraftAssets,
                            ids: dict, translations: dict, user_id: int, now: datetime):
    uuid = data["activity_uuid"]
    root = f"{root}/activities/{uuid}"
    if folder := ACTIVITY_DIR.get(data["activity_type"]):
        data["content"]["filename"] = assets.file(data["content"]["filename"], f"{root}/{folder}")
    blocks = {block["block_uuid"]: block for block in data["blocks"]}
    for block in blocks.values():
        assets.block(block, root)
    images: dict = {}
    for document in (data["content"], data["details"], data["assignment"], translations):
        _restore_media(document, assets, blocks, images, root, uuid)
    for row, field in assignment_texts(data["assignment"], translations):
        row[field] = _restore_markdown(row[field], assets, root)
    activity = Activity(**schema._pick(data, schema._ACTIVITY), extra_metadata=data.get("display"),
                        last_modified_by_id=user_id,
                        org_id=parent["org_id"], course_id=parent["course_id"], **stamp)
    db.add(activity)
    await db.flush()
    parent = parent | {"activity_id": activity.id}
    db.add(ChapterActivity(**parent, order=data["order"], **stamp))
    for block in blocks.values():
        db.add(Block(**block, **parent, **stamp))
    if assignment := data["assignment"]:
        await _restore_assignment(db, assignment, parent, stamp, root, assets, ids)
    for locale, entry in translations.items():
        translated_parent = {"org_id": activity.org_id, "course_id": activity.course_id,
                             "activity_id": activity.id, "locale": locale}
        db.add(_activity_translation(entry, activity, translated_parent, ids, user_id, now))


def _drip_settings(data: dict | None) -> dict | None:
    if data is not None:
        data.update(anchor="enrollment", start_date=None, notify_email=False)
        CourseDripSettings.model_validate(data)
    return data


def _drip_rule(data: dict | None, ids: dict[str, str]) -> dict | None:
    if data is not None:
        data["release_at"] = None
        if data.get("mode") == "date":
            data["mode"] = "immediate"
        if "require_chapters" in data:
            data["require_chapters"] = [ids[key] for key in data["require_chapters"]]
        ChapterDripRule.model_validate(data)
    return data


async def create_draft(db: AsyncSession, package: CheckedPackage, *, org_id: int, user_id: int, name: str,
                       ids: dict[str, str], files: list[str]) -> Course:
    """Flush a new draft and record its object keys for caller-managed cleanup."""
    organization = await db.get(Organization, org_id)
    if organization is None or organization.org_uuid != package.manifest["org_uuid"]:
        raise PackageError("organization_mismatch", "course")

    _assign_ids(package.course, ids)
    data = _rewrite(package.course, ids)
    assets = _DraftAssets(package.assets)
    root = f"content/orgs/{component(organization.org_uuid)}/courses/{data['course_uuid']}"
    now = utcnow()
    stamp = {"creation_date": str(now), "update_date": str(now)}
    try:
        fields = schema._pick(data, schema._COURSE)
        for field in ("thumbnail_image", "thumbnail_video"):
            fields[field] = assets.file(fields[field], f"{root}/thumbnails")
        fields.update(name=name, public=False, published=False, slug=None, drip_settings=_drip_settings(fields["drip_settings"]))
        course = Course(**fields, **stamp, org_id=org_id, open_to_contributors=False,
                        extra_metadata={"package_restore": {"public": data["public"], "published": data["published"]}})
        db.add(course)
        await db.flush()
        db.add(ResourceAuthor(resource_uuid=course.course_uuid, user_id=user_id, authorship=ResourceAuthorshipEnum.CREATOR,
                              authorship_status=ResourceAuthorshipStatusEnum.ACTIVE, **stamp))

        translations = data["translations"] or {}
        parent = {"org_id": org_id, "course_id": course.id}
        for entry in translations.get("languages", []):
            fields = schema._pick(entry, schema._LANGUAGE)
            fields["slug"] = None
            db.add(CourseTranslation(**fields, **parent, source_hash=course_hash(course),
                                     created_at=now, updated_at=now, updated_by_id=user_id))
        for source, chapter_data in zip(package.course["chapters"], data["chapters"]):
            chapter_fields = schema._pick(chapter_data, schema._CHAPTER)
            chapter_fields["thumbnail_image"] = assets.file(chapter_fields["thumbnail_image"], f"{root}/thumbnails")
            chapter_fields["drip_rule"] = _drip_rule(chapter_fields["drip_rule"], ids)
            chapter = Chapter(**chapter_fields, **parent, **stamp)
            db.add(chapter)
            await db.flush()
            chapter_parent = parent | {"chapter_id": chapter.id}
            db.add(CourseChapter(**chapter_parent, order=chapter_data["order"], **stamp))
            for locale, entry in translations.get("chapters", {}).get(source["chapter_uuid"], {}).items():
                db.add(ChapterTranslation(**schema._pick(entry, ("name", "description", "status", "translated_by")),
                                          **chapter_parent, locale=locale, source_hash=chapter_hash(chapter), updated_at=now))
            for source_activity, activity_data in zip(source["activities"], chapter_data["activities"]):
                versions = translations.get("activities", {}).get(source_activity["activity_uuid"], {})
                await _restore_activity(db, activity_data, chapter_parent, stamp, root, assets, ids, versions, user_id, now)
        await db.flush()
        if required := data["required_assignment_uuids"]:
            await stage_policy(db, course, [ids[key] for key in required])
    except (ValidationError, HTTPException):
        raise PackageError("invalid_definition", "course") from None
    await _write_files(assets, files)
    return course
