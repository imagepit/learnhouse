"""Strict, side-effect free preflight of the private teaching archive."""
from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from fastapi import HTTPException
from src.db.courses.assignments import AssignmentCreate, AssignmentTaskCreate
from src.services.courses.activities import code_blanks, java_zip

from . import package_export as schema
from .package_assets import (
    ACTIVITY_DIR, DIAGRAM_NAME, _MEDIA_NODES, assignment_texts, check_embedded, component, markdown_images,
    parse_reference,
)
from .package_format import (
    FORMAT, MAX_FILE_BYTES, MAX_FILES, MAX_JSON_BYTES, MAX_TOTAL_BYTES, SCHEMA_VERSION,
    PackageError, canonical, digest, record,
)

_MANIFEST = ("format", "schema_version", "org_uuid", "course_uuid", "version", "revision",
             "exported_at", "published", "public", "files", "content_sha256")
_EXCLUDED = ["enrollments", "progress", "submissions", "grades", "credentials", "permissions"]


@dataclass(frozen=True)
class CheckedPackage:
    manifest: dict
    course: dict
    assets: dict[str, bytes]
    summary: dict
    sha256: str


def _ensure(condition, location="course", reason="invalid_definition"):
    if not condition:
        raise PackageError(reason, location)


def _shape(row, fields, location):
    _ensure(isinstance(row, dict) and row.keys() == set(fields), location)
    return row


def _read(raw):
    # No extraction, no compression and no aliases. Check the directory before
    # reading payloads. Also count repeated or overlapping entries towards limits.
    with ZipFile(io.BytesIO(raw)) as archive:
        items = archive.infolist()
        _ensure(2 <= len(items) <= MAX_FILES and sum(i.file_size for i in items) <= MAX_TOTAL_BYTES,
                "archive", "package_limit")
        files = {}
        for item in items:
            name = item.filename
            is_json = name in ("manifest.json", "course.json")
            _ensure((is_json or re.fullmatch(r"assets/[a-f0-9]{64}", name))
                    and name == item.orig_filename and name not in files
                    and item.compress_type == ZIP_STORED and item.compress_size == item.file_size
                    and not item.flag_bits and (item.external_attr >> 28) in (0, 8),
                    "archive", "invalid_entry")
            _ensure(0 < item.file_size <= (MAX_JSON_BYTES if is_json else MAX_FILE_BYTES),
                    "archive", "package_limit")
            data = archive.read(item)
            _ensure(is_json or name == "assets/" + digest(data), "assets", "asset_mismatch")
            files[name] = data
    manifest = files.pop("manifest.json")
    course = files["course.json"]
    meta = _shape(json.loads(manifest.decode()), _MANIFEST, "manifest")
    document = json.loads(course.decode())
    _ensure(canonical(meta) == manifest and canonical(document) == course, "archive", "invalid_json")
    _ensure(meta["format"] == FORMAT and type(meta["schema_version"]) is int
            and meta["schema_version"] == SCHEMA_VERSION, "manifest", "unsupported_format")
    index = canonical({path: record(data) for path, data in files.items()})
    _ensure(index == canonical(meta["files"]) and digest(index) == meta["content_sha256"],
            "manifest", "index_mismatch")
    return meta, document, {path[7:]: data for path, data in files.items() if path.startswith("assets/")}


class _References:
    def __init__(self, assets):
        self.assets = assets
        self.used = set()
        self.ids = set()

    def identifier(self, value, path):
        _ensure(component(value) not in self.ids, path)
        self.ids.add(value)
        return value

    def file(self, ref):
        if ref:
            key, _ = parse_reference(ref)
            _ensure(key in self.assets, "assets", "missing_asset")
            self.used.add(key)

    def markdown(self, text, path):
        for reference in markdown_images(text):
            self.file(reference)
            name = parse_reference(reference)[1]
            _ensure(re.fullmatch(r"image\.(png|jpg|gif|webp|svg)", name) or DIAGRAM_NAME.fullmatch(name), path)

    def embedded(self, doc, blocks, path):
        if isinstance(doc, list):
            for child in doc:
                self.embedded(child, blocks, path)
        if isinstance(doc, dict):
            if sql := doc.get("sqliteDbPath"):
                self.file(sql)
                _ensure(parse_reference(sql)[1].lower().endswith((".db", ".sqlite", ".sqlite3")), path)
            if doc.get("type") == "blockRichMarkdown":
                self.markdown((doc.get("attrs") or {}).get("source", ""), path)
            if doc.get("type") in _MEDIA_NODES:
                attrs = doc["attrs"]
                if attrs.get("packageImage"):
                    _ensure(doc["type"] == "blockImage" and not attrs.get("blockObject"), path)
                    self.file(attrs["packageImage"])
                else:
                    block = attrs.get("blockObject") or {}
                    _ensure(block and blocks.get(block.get("block_uuid")) == block, path, "missing_block")
            for child in doc.values():
                self.embedded(child, blocks, path)

    def assignment(self, assignment, path):
        _shape(assignment, (*schema._ASSIGNMENT, "tasks", "peer_review"), path)
        AssignmentCreate.model_validate(assignment | dict.fromkeys(("org_id", "course_id", "chapter_id", "activity_id"), 1))
        uid = self.identifier(assignment["assignment_uuid"], path)
        self.file(assignment["solution_file"])
        tasks = {}
        for i, task in enumerate(assignment["tasks"]):
            loc = f"{path}.tasks[{i}]"
            _shape(task, schema._TASK, loc)
            AssignmentTaskCreate.model_validate(task)
            tasks[self.identifier(task["assignment_task_uuid"], loc)] = task
            _ensure(schema._task_definition(task, loc) == task, loc)
            if task["assignment_type"] in ("QUIZ", "FORM"):
                items, id_key = (("options", "optionUUID") if task["assignment_type"] == "QUIZ"
                                 else ("blanks", "blankUUID"))
                for q in schema._index(task["contents"].get("questions", []), "questionUUID", loc).values():
                    schema._index(q.get(items, []), id_key, loc)
            if task["assignment_type"] == "CODE" and code_blanks.is_code_blanks(task["contents"]):
                try:
                    code_blanks.validate_definition(task["contents"], task["max_grade_value"])
                except HTTPException:
                    raise PackageError("invalid_definition", loc) from None
            if java_zip.is_java_zip(task["contents"]):
                try:
                    java_zip.validate_definition(task["contents"])
                except HTTPException:
                    raise PackageError("invalid_definition", loc) from None
            self.file(task["reference_file"])
        instructions = assignment["ai_grading_task_instructions"] or {}
        _ensure(set(instructions) <= tasks.keys(), path)
        _ensure(schema._peer_definition(assignment["peer_review"], path) == assignment["peer_review"], path)
        return uid, sum(t["max_grade_value"] or 0 for t in tasks.values())

    def activity(self, act, translations, path):
        fields = (*schema._ACTIVITY, "blocks", "assignment", "order")
        _shape(act, (*fields, "display") if "display" in act else fields, path)
        if "display" in act:
            display = act["display"]
            _ensure(act["activity_sub_type"] == "SUBTYPE_DYNAMIC_PAGE" and isinstance(display, dict)
                    and display.keys() <= {"reader_layout", "executable_examples"}
                    and display.get("reader_layout", "sections") == "sections"
                    and display.get("executable_examples", True) is True, path)
        uid = self.identifier(act["activity_uuid"], path)
        kind = act["activity_type"]
        _ensure(act["activity_sub_type"] in schema._ACTIVITY_TYPES.get(kind, ()), path, "unsupported_activity")
        if kind in ACTIVITY_DIR:
            _ensure(act["content"].get("filename"), path, "missing_asset")
            self.file(act["content"]["filename"])
        blocks = {}
        for block in act["blocks"]:
            _shape(block, schema._BLOCK, path)
            blocks[self.identifier(block["block_uuid"], path)] = block
            _ensure(block["block_type"] in schema._BLOCK_TYPES, path, "unsupported_block")
            meta = block["content"]
            component(meta["file_format"])
            _ensure(meta["file_id"], path, "missing_asset")
            self.file(meta["file_id"])
        self.embedded(act, blocks, path)
        self.embedded(translations.get(uid), blocks, path)
        for row, field in assignment_texts(act["assignment"], translations.get(uid)):
            self.markdown(row[field], path)
        _ensure((kind == "TYPE_ASSIGNMENT") == (act["assignment"] is not None), path)
        return uid


def _validate(course, assets):
    _shape(course, (*schema._COURSE, "chapters", "translations", "required_assignment_uuids"), "course")
    check_embedded(course)
    _ensure(schema._document(course) == course, "course")
    refs = _References(assets)
    refs.identifier(course["course_uuid"], "course")
    refs.file(course["thumbnail_image"])
    refs.file(course["thumbnail_video"])
    chapters = {row["chapter_uuid"] for row in course["chapters"]}
    activities, eligible = set(), set()
    translations = course["translations"] or {}
    assignment_count = task_count = 0
    for ci, chapter in enumerate(course["chapters"]):
        path = f"chapters[{ci}]"
        _shape(chapter, (*schema._CHAPTER, "order", "activities"), path)
        requires = (chapter["drip_rule"] or {}).get("require_chapters", [])
        schema._reference_list(requires, chapters, path)
        refs.identifier(chapter["chapter_uuid"], path)
        refs.file(chapter["thumbnail_image"])
        for ai, act in enumerate(chapter["activities"]):
            loc = f"{path}.activities[{ai}]"
            activities.add(refs.activity(act, translations.get("activities", {}), loc))
            if (assignment := act["assignment"]) is not None:
                key, points = refs.assignment(assignment, loc + ".assignment")
                if act["published"] and assignment["published"] and not assignment["ungraded"] and points > 0:
                    eligible.add(key)
                assignment_count += 1
                task_count += len(assignment["tasks"])
    required = schema._reference_list(course["required_assignment_uuids"], eligible, "required_assignment_uuids")
    _ensure(len(set(required)) == len(required), "required_assignment_uuids")
    if translations:
        _shape(translations, ("version", "default_locale", "languages", "chapters", "activities"), "translations")
        locales = {row["locale"] for row in translations["languages"]}
        _ensure(translations["version"] == 1 and len(locales) == len(translations["languages"]), "translations")
        for field, allowed in (("chapters", chapters), ("activities", activities)):
            for key, rows in translations[field].items():
                _ensure(key in allowed and rows.keys() <= locales, "translations")
    _ensure(refs.used == assets.keys(), "assets", "unreferenced_asset")
    schema._links(course, course["course_uuid"], activities, "course")
    return {"chapters": len(chapters), "activities": len(activities), "assignments": assignment_count,
            "tasks": task_count, "required": len(required), "assets": len(assets),
            "languages": len(translations.get("languages", []))}


def _review(course):
    # Positions are one-based. Never put names, instructions or grading data in the report.
    items = []

    def note(setting, **position):
        items.append({"setting": setting, **position})

    if course["published"] or course["public"]:
        note("publication")
    drip = course["drip_settings"] or {}
    if drip.get("start_date") or drip.get("anchor") == "fixed_date":
        note("calendar")
    if drip.get("notify_email"):
        note("notifications")
    for ci, chapter in enumerate(course["chapters"], 1):
        if (chapter["drip_rule"] or {}).get("release_at"):
            note("calendar", chapter=ci)
        for ai, activity in enumerate(chapter["activities"], 1):
            if not (assignment := activity["assignment"]):
                continue
            pos = {"chapter": ci, "activity": ai}
            if assignment["due_date"] or (assignment["peer_review"] or {}).get("review_due_date"):
                note("deadlines", **pos)
            if assignment["ai_grading_mode"] not in ("OFF", None):
                note("ai_grading", **pos)
            code = any(t["assignment_type"] == "CODE" for t in assignment["tasks"])
            if code or any(java_zip.is_java_zip(t["contents"]) for t in assignment["tasks"]):
                note("external_grading", **pos)
            if assignment["auto_grading"] and (code or assignment["ungraded"]):
                note("auto_grading", **pos)
    return items


def check_package(raw: bytes, *, expected_sha256: str, org_uuid: str) -> CheckedPackage:
    """The trusted digest comes from the org's ledger, never from a ZIP entry."""
    _ensure(len(raw) <= MAX_TOTAL_BYTES + 256 * MAX_FILES, "archive", "package_limit")
    _ensure(digest(raw) == expected_sha256, "archive", "archive_mismatch")
    try:
        meta, course, assets = _read(raw)
        _ensure(meta["org_uuid"] == org_uuid, "manifest", "organization_mismatch")
        _ensure(all(isinstance(meta[k], str) and meta[k] for k in ("version", "revision", "exported_at"))
                and meta["course_uuid"] == course["course_uuid"]
                and all(type(meta[k]) is bool and meta[k] is course[k] for k in ("published", "public")),
                "manifest", "metadata_mismatch")
        counts = _validate(course, assets)
    except PackageError:
        raise
    except (BadZipFile, ValueError, TypeError, AttributeError, KeyError, RecursionError, OverflowError) as exc:
        raise PackageError("invalid_archive", "archive") from exc
    details = _review(course)
    summary = {"version": meta["version"], "counts": counts, "review_items": details,
               "review": list(dict.fromkeys(item["setting"] for item in details)),
               "excluded": _EXCLUDED.copy(), "published": meta["published"], "public": meta["public"]}
    return CheckedPackage(meta, course, assets, summary, expected_sha256)
