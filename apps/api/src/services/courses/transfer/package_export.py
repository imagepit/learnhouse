"""Read the teaching package from the caller's database transaction."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum

from sqlalchemy import String, cast, or_, select
from sqlalchemy.orm import Session
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity
from src.db.courses.assignments import Assignment, AssignmentTask
from src.db.courses.blocks import Block
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CourseCompletionRule
from src.db.courses.peer_reviews import AssignmentPeerReviewSettings
from src.db.courses.translations import ActivityTranslation, ChapterTranslation, CourseTranslation
from src.db.organizations import Organization
from src.services.courses.activities import java_zip
from src.services.courses.activities.comment_marks import strip_comment_marks
from src.services.courses.translations.assignments import content_strings
from src.services.courses.translations.content import apply_segments, current_translations, iter_segments

from . import package_assets
from .package_format import PackageError, build_package


_COURSE = (
    "course_uuid", "name", "description", "about", "learnings", "tags", "thumbnail_type",
    "thumbnail_image", "thumbnail_video", "public", "published", "slug", "default_locale",
    "seo", "drip_settings",
)
_CHAPTER = ("chapter_uuid", "name", "description", "thumbnail_image", "lock_type", "drip_rule")
_ACTIVITY = (
    "activity_uuid", "name", "activity_type", "activity_sub_type", "content", "details",
    "published", "lock_type",
)
_BLOCK = ("block_uuid", "block_type", "content")
_ASSIGNMENT = (
    "assignment_uuid", "title", "description", "description_format", "due_date", "published",
    "grading_type", "auto_grading", "anti_copy_paste", "show_correct_answers", "allow_retries",
    "max_retries", "pass_threshold_percentage", "ungraded", "solution", "solution_format",
    "solution_file", "solution_reveal", "ai_grading_mode", "ai_grading_instructions",
    "ai_grading_task_instructions",
)
_TASK = (
    "assignment_task_uuid", "title", "description", "description_format", "hint",
    "reference_file", "assignment_type", "contents", "max_grade_value", "order",
)
_PEER = (
    "enabled", "reviews_required", "require_reviews_to_see_feedback", "review_due_date",
    "anonymity", "self_review_enabled", "calibration_enabled", "helpfulness_enabled",
    "revision_plan_enabled", "prompts", "rubric", "score_mode", "min_reviews_for_score",
    "calibration_samples",
)
_LANGUAGE = (
    "locale", "status", "translated_by", "name", "description", "about", "learnings",
    "tags", "seo", "slug",
)
_ACTIVITY_TYPES = {
    "TYPE_DYNAMIC": {"SUBTYPE_DYNAMIC_PAGE"},
    "TYPE_DOCUMENT": {"SUBTYPE_DOCUMENT_PDF"},
    "TYPE_VIDEO": {"SUBTYPE_VIDEO_HOSTED"},
    "TYPE_ASSIGNMENT": {"SUBTYPE_ASSIGNMENT_ANY"},
}
_BLOCK_TYPES = {"BLOCK_IMAGE", "BLOCK_AUDIO", "BLOCK_VIDEO", "BLOCK_DOCUMENT_PDF"}
_TASK_FIELDS = {
    "FILE_SUBMISSION": (*java_zip.FILE_FIELDS, *java_zip.DEFINITION_FIELDS),
    "SHORT_ANSWER": ("imagepit_multiline", "prompt", "correct_answers", "match_mode", "explanation"),
    "NUMBER_ANSWER": ("prompt", "correct_value", "tolerance", "unit", "explanation"),
    "QUIZ": ("questions", "grading_mode", "explanation"),
    "FORM": ("questions", "grading_mode", "explanation"),
    "CODE": (
        "format", "template", "blanks", "gradingLanguageId", "language_id", "starter_code",
        "solution_code", "grading_mode", "test_cases", "run_on_student_pc", "allow_student_run",
        "show_test_details_on_fail", "show_hidden_test_count", "require_passing_to_submit",
        "show_solution_after_submit", "explanation",
    ),
}
_ENUM_NAMES = {"activity_type", "activity_sub_type", "block_type", "assignment_type"}
_PARENT = ("id", "org_id", "course_id")
_SEO = (
    "title", "description", "keywords", "canonical_url", "og_title", "og_description",
    "og_image", "twitter_card", "twitter_title", "twitter_description", "robots_noindex",
    "robots_nofollow", "enable_jsonld",
)
_RELEASE_SETTINGS = ("enabled", "anchor", "start_date", "notify_email")
_RELEASE_RULE = ("mode", "delay_days", "release_at", "require_previous", "require_chapters", "available_days")
_PRIVATE_JSON_FIELDS = {
    "access_token", "api_key", "authorization", "client_secret", "credentials", "execution_token",
    "external_auth", "external_authentication", "grading_seed", "judge0_config", "judge0_token",
    "last_modified_by_id", "learner_notes", "org_id", "organization_id", "password", "refresh_token",
    "secret", "session_uuid", "sessionUuid", "signed_url", "submission", "submission_id",
    "submissions", "task_submission", "user_id", "user_email", "version_salt",
    "course_id", "chapter_id", "activity_id", "assignment_id", "assignment_task_id", "block_id",
}
_ACTIVITY_LINK = re.compile(
    r"/course/(?:course_)?([\da-f-]{36})/activity/(?:activity_)?([\da-f-]{36})(?![\da-f-])",
    re.IGNORECASE,
)


@dataclass
class CourseSnapshot:
    course: dict
    org_uuid: str
    metadata: dict[str, dict]


def _rows(session, model, fields, *filters, order=()):
    # Column queries bypass the ORM identity map on both reads. Read enum names
    # as text where a newer task/activity kind needs a domain-specific error.
    columns = model.__table__.c
    selected = [
        cast(columns[field], String).label(field) if field in _ENUM_NAMES else columns[field]
        for field in fields
    ]
    stmt = select(*selected).where(*filters)
    if order:
        stmt = stmt.order_by(*(columns[key] if isinstance(key, str) else key for key in order))
    return session.execute(stmt).mappings().all()


def _pick(value, fields):
    return {
        key: value[key].value if isinstance(value[key], Enum) else value[key]
        for key in fields if key in value
    }


def _json_object(value, location):
    if not isinstance(value, dict):
        raise PackageError("invalid_definition", location)
    return value


def _optional_fields(value, fields, location):
    return None if value is None else _pick(_json_object(value, location), fields)


def _document(value):
    # Editor attributes are extensible. Keep authored content, stripping
    # operational fields and numeric database IDs in embedded row snapshots.
    if isinstance(value, dict):
        return {
            key: _document(child) for key, child in value.items()
            if key not in _PRIVATE_JSON_FIELDS and not (key == "id" and type(child) is int)
        }
    if isinstance(value, list):
        return [_document(child) for child in value]
    return value


def _definition_items(value, fields, location):
    if not isinstance(value, list):
        raise PackageError("invalid_definition", location)
    return [_pick(_json_object(item, location), fields) for item in value]


def _task_definition(task, location):
    kind = task["assignment_type"]
    fields = _TASK_FIELDS.get(kind)
    if fields is None:
        raise PackageError("unsupported_task", location)
    result = _pick(task, _TASK)
    contents = _pick(_json_object(task["contents"], location), fields)
    if kind in ("QUIZ", "FORM") and "questions" in contents:
        key = "options" if kind == "QUIZ" else "blanks"
        contents["questions"] = _definition_items(
            contents["questions"],
            ("questionUUID", "questionText", "questionTextFormat", "response_type",
             "explanation", "feedback", key), location,
        )
        for question in contents["questions"]:
            if key in question:
                question[key] = _definition_items(
                    question[key],
                    ("optionUUID", "text", "fileID", "type", "assigned_right_answer", "feedback")
                    if kind == "QUIZ" else ("blankUUID", "placeholder", "correctAnswer", "hint"),
                    location,
                )
    if kind == "CODE":
        if contents.get("format") not in (None, "code_blanks"):
            raise PackageError("unsupported_task", location)
        if "blanks" in contents:
            contents["blanks"] = _definition_items(contents["blanks"], ("id", "mode", "answer"), location)
        if "test_cases" in contents:
            contents["test_cases"] = _definition_items(
                contents["test_cases"],
                ("id", "label", "stdin", "expectedStdout", "expected_stdout", "hidden", "weight"),
                location,
            )
    if kind == "FILE_SUBMISSION" and "format" in contents:
        if contents["format"] != java_zip.FORMAT:
            raise PackageError("unsupported_task", location)
        contents["support_files"] = _definition_items(contents["support_files"], ("path", "content"), location)
        contents["test_cases"] = _definition_items(
            contents["test_cases"], ("id", "label", "stdin", "expectedStdout", "weight"), location
        )
    result["contents"] = _document(contents)
    return result


def _peer_definition(row, location):
    if row is None:
        return None
    result = _pick(row, _PEER)
    if result["prompts"] is not None:
        result["prompts"] = _definition_items(result["prompts"], ("key", "label", "min_chars"), location)
    result["rubric"] = _definition_items(result["rubric"], ("id", "title", "description", "levels"), location)
    for item in result["rubric"]:
        item["levels"] = _definition_items(
            item.get("levels"), ("id", "points", "label", "description"), location
        )
    result["calibration_samples"] = _definition_items(
        result["calibration_samples"], ("id", "title", "content", "scores", "explanation"), location
    )
    return _document(result)


def _scoped(row, org_id, course_id, location):
    if row["org_id"] != org_id or row["course_id"] != course_id:
        raise PackageError("cross_course_dependency", location)


def _reference_list(value, allowed, location):
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise PackageError("invalid_definition", location)
    if set(value) - allowed:
        raise PackageError("cross_course_dependency", location)
    return value


def _index(rows, key, location):
    result = {}
    for row in rows:
        identifier = row[key]
        if not identifier or identifier in result:
            raise PackageError("invalid_definition", location)
        result[identifier] = row
    return result


def _group(rows, key):
    result = defaultdict(list)
    for row in rows:
        result[row[key]].append(row)
    return result


def _links(value, course_uuid, activities, location):
    if isinstance(value, str):
        for course, activity in _ACTIVITY_LINK.findall(value):
            if course != course_uuid.removeprefix("course_") or f"activity_{activity}" not in activities:
                raise PackageError("cross_course_dependency", location)
    elif isinstance(value, dict):
        for child in value.values():
            _links(child, course_uuid, activities, location)
    elif isinstance(value, list):
        for child in value:
            _links(child, course_uuid, activities, location)


def _translate_assignment(value, assignment):
    if not isinstance(value, dict) or assignment is None:
        return None
    result = {}
    if isinstance(value.get("assignment"), dict):
        result["assignment"] = _pick(value["assignment"], ("title", "description"))
    translated_tasks = value.get("tasks")
    if isinstance(translated_tasks, dict):
        result["tasks"] = {}
        for task in assignment["tasks"]:
            uuid = task["assignment_task_uuid"]
            data = translated_tasks.get(uuid)
            if not isinstance(data, dict):
                continue
            entry = _pick(data, ("title", "description", "hint"))
            if isinstance(data.get("contents"), dict):
                entry["contents"] = _pick(data["contents"], content_strings(task["contents"]))
            result["tasks"][uuid] = entry
    return _document(result)


def _translations(session, course, chapters, activities, org_id, course_id):
    languages = []
    for row in _rows(session, CourseTranslation, (*_LANGUAGE, "org_id", "course_id"),
                     CourseTranslation.course_id == course_id, order=("locale",)):
        _scoped(row, org_id, course_id, "translations.languages")
        entry = _pick(row, _LANGUAGE)
        entry["seo"] = _optional_fields(entry["seo"], _SEO, "translations.languages.seo")
        languages.append(entry)

    out = {
        "version": 1, "default_locale": course["default_locale"], "languages": languages,
        "chapters": {}, "activities": {},
    }
    known_locales = {entry["locale"] for entry in languages}
    fields = ("name", "status", "translated_by")
    for row in _rows(
        session, ChapterTranslation, ("chapter_id", "locale", "description", *fields, "org_id", "course_id"),
        or_(ChapterTranslation.course_id == course_id, ChapterTranslation.chapter_id.in_(chapters)),
    ):
        _scoped(row, org_id, course_id, "translations.chapters")
        chapter = chapters.get(row["chapter_id"])
        if chapter is None or row["locale"] not in known_locales:
            raise PackageError("cross_course_dependency", "translations.chapters")
        out["chapters"].setdefault(chapter["chapter_uuid"], {})[row["locale"]] = _pick(
            row, (*fields, "description")
        )
    for row in _rows(
        session, ActivityTranslation, ("activity_id", "locale", "content", "extra", *fields, "org_id", "course_id"),
        or_(ActivityTranslation.course_id == course_id, ActivityTranslation.activity_id.in_(activities)),
    ):
        _scoped(row, org_id, course_id, "translations.activities")
        activity = activities.get(row["activity_id"])
        if activity is None or row["locale"] not in known_locales:
            raise PackageError("cross_course_dependency", "translations.activities")
        entry = _pick(row, fields)
        entry["extra"] = _translate_assignment(row["extra"], activity["assignment"])
        if activity["activity_sub_type"] == "SUBTYPE_DYNAMIC_PAGE" and row["content"]:
            source = activity["content"]
            translated = _document(strip_comment_marks(row["content"]))
            segments = current_translations(source, translated)
            if segments and len(segments) == len(iter_segments(source)) and apply_segments(source, segments)[0] == translated:
                entry["segments"] = segments
            else:
                entry["content"] = translated
        out["activities"].setdefault(activity["activity_uuid"], {})[row["locale"]] = entry
    return out if languages else None


def collect_course(session: Session, *, org_id: int, course_id: int) -> CourseSnapshot:
    """Read plain data from the caller's transaction, including flushed changes."""
    rows = _rows(session, Course, _COURSE, Course.id == course_id, Course.org_id == org_id)
    org = _rows(session, Organization, ("org_uuid",), Organization.id == org_id)
    if not rows or not org:
        raise PackageError("course_not_found", "course")
    course = _pick(rows[0], _COURSE)
    course["seo"] = _optional_fields(course["seo"], _SEO, "course.seo")
    course["drip_settings"] = _optional_fields(course["drip_settings"], _RELEASE_SETTINGS, "course.drip_settings")

    chapter_links = _rows(
        session, CourseChapter, ("chapter_id", "org_id", "course_id", "order"),
        CourseChapter.course_id == course_id, order=("order", "id"),
    )
    chapters = _index(
        _rows(session, Chapter, (*_PARENT, *_CHAPTER), Chapter.id.in_([row["chapter_id"] for row in chapter_links])),
        "id", "chapters",
    )
    activity_links = _rows(
        session, ChapterActivity, ("activity_id", "chapter_id", "org_id", "course_id", "order"),
        or_(ChapterActivity.course_id == course_id, ChapterActivity.chapter_id.in_(chapters)),
        order=("order", "id"),
    )
    activities = _index(
        _rows(session, Activity, (*_PARENT, *_ACTIVITY, "extra_metadata"),
              Activity.id.in_([row["activity_id"] for row in activity_links])),
        "id", "activities",
    )
    blocks = _group(
        _rows(session, Block, (*_PARENT, *_BLOCK, "activity_id"),
              Block.activity_id.in_(activities), order=("id",)),
        "activity_id",
    )
    assignments = _index(
        _rows(session, Assignment, (*_PARENT, *_ASSIGNMENT, "activity_id"),
              Assignment.activity_id.in_(activities)),
        "activity_id", "assignments",
    )
    assignment_ids = [row["id"] for row in assignments.values()]
    tasks = _group(
        _rows(session, AssignmentTask, (*_PARENT, *_TASK, "assignment_id", "activity_id"),
              AssignmentTask.assignment_id.in_(assignment_ids),
              order=(AssignmentTask.__table__.c.order.asc().nulls_last(), "id")),
        "assignment_id",
    )
    peer_settings = _index(
        _rows(session, AssignmentPeerReviewSettings, (*_PEER, "assignment_id", "org_id"),
              AssignmentPeerReviewSettings.assignment_id.in_(assignment_ids)),
        "assignment_id", "assignments.peer_review",
    )
    chapter_uuids = set(_index(chapters.values(), "chapter_uuid", "chapters"))
    activity_uuids = set(_index(activities.values(), "activity_uuid", "activities"))
    assignment_uuids = set(_index(assignments.values(), "assignment_uuid", "assignments"))
    _index(activity_links, "activity_id", "activities")
    _index(chapter_links, "chapter_id", "chapters")
    for link in activity_links:
        _scoped(link, org_id, course_id, "activities")
        if link["chapter_id"] not in chapters:
            raise PackageError("cross_course_dependency", "activities")
    links_by_chapter = _group(activity_links, "chapter_id")

    chapter_data = {}
    activity_data = {}
    metadata = {}
    for ci, link in enumerate(chapter_links):
        location = f"chapters[{ci}]"
        _scoped(link, org_id, course_id, location)
        chapter = chapters.get(link["chapter_id"])
        if chapter is None:
            raise PackageError("missing_definition", location)
        _scoped(chapter, org_id, course_id, location)
        data = _pick(chapter, _CHAPTER)
        data["order"] = link["order"]
        data["drip_rule"] = _optional_fields(data["drip_rule"], _RELEASE_RULE, f"{location}.drip_rule")
        if data["drip_rule"] and "require_chapters" in data["drip_rule"]:
            _reference_list(data["drip_rule"]["require_chapters"], chapter_uuids, f"{location}.drip_rule")
        data["activities"] = []
        chapter_data[chapter["id"]] = data
        for ai, item in enumerate(links_by_chapter[chapter["id"]]):
            path = f"{location}.activities[{ai}]"
            activity = activities.get(item["activity_id"])
            if activity is None:
                raise PackageError("missing_definition", path)
            _scoped(activity, org_id, course_id, path)
            entry = _pick(activity, _ACTIVITY)
            if entry["activity_sub_type"] not in _ACTIVITY_TYPES.get(entry["activity_type"], ()):
                raise PackageError("unsupported_activity", path)
            meta = activity["extra_metadata"] or {}
            # Outline identifiers and synchronization settings are not portable.
            # Keep only the display mode and the existing executable-example opt-in.
            if entry["activity_type"] == "TYPE_VIDEO" and any(meta.get(k) for k in ("captions", "chapters", "thumbnail")):
                raise PackageError("unsupported_asset", path)
            if entry["activity_sub_type"] == "SUBTYPE_DYNAMIC_PAGE":
                document_id = (meta.get("outline") or {}).get("documentId")
                display = {}
                if meta.get("reader_layout") == "sections":
                    display["reader_layout"] = "sections"
                if meta.get("executable_examples") is True or (isinstance(document_id, str) and document_id):
                    display["executable_examples"] = True
                if display:
                    entry["display"] = display
            entry["order"] = item["order"]
            entry["content"] = _document(strip_comment_marks(entry["content"]))
            entry["details"] = _document(entry["details"])
            entry["blocks"] = []
            for bi, block in enumerate(blocks[activity["id"]]):
                block_path = f"{path}.blocks[{bi}]"
                _scoped(block, org_id, course_id, block_path)
                if block["block_type"] not in _BLOCK_TYPES:
                    raise PackageError("unsupported_block", block_path)
                exported = _pick(block, _BLOCK)
                exported["content"] = _document(exported["content"])
                entry["blocks"].append(exported)
            _index(entry["blocks"], "block_uuid", f"{path}.blocks")
            entry["assignment"] = _collect_assignment(
                assignments.get(activity["id"]), entry["activity_type"],
                tasks, peer_settings, org_id, course_id, f"{path}.assignment",
            )
            data["activities"].append(entry)
            activity_data[activity["id"]] = entry
            metadata[entry["activity_uuid"]] = activity["extra_metadata"] or {}

    rule = _rows(
        session, CourseCompletionRule, ("required_assignment_uuids",),
        CourseCompletionRule.course_id == course_id,
    )
    course["required_assignment_uuids"] = _reference_list(
        rule[0]["required_assignment_uuids"] if rule else [], assignment_uuids, "required_assignment_uuids"
    )
    course["chapters"] = list(chapter_data.values())
    course["translations"] = _translations(session, course, chapter_data, activity_data, org_id, course_id)
    _links(course, course["course_uuid"], activity_uuids, "course")
    return CourseSnapshot(course, org[0]["org_uuid"], metadata)


def _collect_assignment(row, activity_type, tasks, peer_settings, org_id, course_id, location):
    if row is None:
        if activity_type == "TYPE_ASSIGNMENT":
            raise PackageError("missing_definition", location)
        return None
    if activity_type != "TYPE_ASSIGNMENT":
        raise PackageError("unsupported_activity", location)
    _scoped(row, org_id, course_id, location)
    result = _pick(row, _ASSIGNMENT)
    result["tasks"] = []
    for index, task in enumerate(tasks[row["id"]]):
        task_path = f"{location}.tasks[{index}]"
        _scoped(task, org_id, course_id, task_path)
        if task["activity_id"] != row["activity_id"]:
            raise PackageError("cross_course_dependency", task_path)
        result["tasks"].append(_task_definition(task, task_path))
    task_uuids = set(_index(result["tasks"], "assignment_task_uuid", f"{location}.tasks"))
    instructions = result["ai_grading_task_instructions"]
    if instructions is not None:
        result["ai_grading_task_instructions"] = _pick(_json_object(instructions, location), task_uuids)
    peer = peer_settings.get(row["id"])
    if peer is not None and peer["org_id"] != org_id:
        raise PackageError("cross_course_dependency", f"{location}.peer_review")
    result["peer_review"] = _peer_definition(peer, f"{location}.peer_review")
    return result


async def export_package(
    db: AsyncSession, *, org_id: int, course_id: int, version: str, revision: str, exported_at: str,
) -> bytes:
    """Build privately for an authorized caller, and reject observable source edits."""
    snapshot = await db.run_sync(collect_course, org_id=org_id, course_id=course_id)

    def build() -> bytes:
        course = deepcopy(snapshot.course)
        assets = package_assets.collect_assets(
            course, org_uuid=snapshot.org_uuid, metadata=deepcopy(snapshot.metadata),
        )
        return build_package(
            course, assets, org_uuid=snapshot.org_uuid, version=version,
            revision=revision, exported_at=exported_at,
        )

    package = await asyncio.to_thread(build)
    try:
        current = await db.run_sync(collect_course, org_id=org_id, course_id=course_id)
    except PackageError as exc:
        raise PackageError("source_changed", exc.location) from None
    if current != snapshot:
        raise PackageError("source_changed", "course")
    return package
