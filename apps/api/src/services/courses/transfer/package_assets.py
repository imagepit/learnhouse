"""Collect only referenced course assets. No directory walk or URL download."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from botocore.exceptions import BotoCoreError, ClientError
from markdown_it import MarkdownIt
from src.services.media.outline_images import get_activity_image, read_outline_image

from . import storage_utils
from .package_format import MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, PackageError, digest

ASSET_PREFIX = "package://assets/"
BLOCK_DIR = {"BLOCK_IMAGE": "imageBlock", "BLOCK_AUDIO": "audioBlock",
             "BLOCK_VIDEO": "videoBlock", "BLOCK_DOCUMENT_PDF": "pdfBlock"}
ACTIVITY_DIR = {"TYPE_VIDEO": "video", "TYPE_DOCUMENT": "documentpdf"}
_MEDIA_NODES = {"blockImage", "blockPDF", "blockVideo", "blockAudio"}
_IMAGE_EXTENSION = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif",
                    "image/webp": "webp", "image/svg+xml": "svg"}
_SIGNED = re.compile(r"[?&](?:x-amz-[^= &]+|signature|token|access_token|x-goog-signature)=", re.I)
# Lesson diagrams keep their name: content delivery uses it to serve them as SVG.
DIAGRAM_NAME = re.compile(r"diagram_[0-9a-f]{32}\.svg")
_STEP_IMAGE = re.compile(r"[^/]+\.(png|jpe?g|gif|webp)")
_MARKDOWN = MarkdownIt("commonmark", {"html": False})
_MARKDOWN_FIELDS = {
    "source", "description", "about", "question", "questionText", "feedback", "explanation",
    "solution", "text", "body", "prompt", "instructions", "markdown", "content",
}


def markdown_images(text: str):
    """Match the rendered Markdown, ignoring literal examples in code spans and fences."""
    if "![" not in text and not _SIGNED.search(text):
        return
    for block in _MARKDOWN.parse(text):
        for token in block.children or ():
            if token.type == "image":
                yield token.attrGet("src") or ""
            elif token.type == "link_open" and _SIGNED.search(token.attrGet("href") or ""):
                raise PackageError("signed_url")
            elif token.type == "text" and _SIGNED.search(token.content):
                raise PackageError("signed_url")


def assignment_texts(assignment: dict | None, translations: dict | None = None):
    """Yield (row, field) for the Markdown that learners read around an assignment."""
    if not assignment:
        return
    rows = [(assignment, "description"), (assignment, "solution")]
    rows += [(task, "description") for task in assignment.get("tasks") or ()]
    for entry in (translations or {}).values():
        extra = entry.get("extra") or {}
        rows += [(row, "description") for row in (extra.get("assignment") or {}, *(extra.get("tasks") or {}).values())]
    for row, field in rows:
        if isinstance(row.get(field), str):
            yield row, field


def component(value: str) -> str:
    """Names in mapped paths are single components, including on object storage."""
    if (not isinstance(value, str) or not value or value.startswith(".")
            or len(value.encode()) > 255 or any(c in value for c in "/\\:?#%")
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise PackageError("invalid_asset")
    return value


def parse_reference(value: str) -> tuple[str, str]:
    raw = value.removeprefix(ASSET_PREFIX)
    key, _, name = raw.partition("/")
    if raw == value or not re.fullmatch("[0-9a-f]{64}", key):
        raise PackageError("invalid_asset")
    return key, component(name)


def _read_file(path: str) -> bytes:
    if storage_utils.get_content_delivery_type() == "s3api":
        response = storage_utils.get_storage_client().get_object(
            Bucket=storage_utils.get_s3_bucket_name(), Key=path)
        stream = response["Body"]
        try:
            if not 0 < response["ContentLength"] <= MAX_FILE_BYTES:
                raise PackageError("asset_size")
            data = stream.read(MAX_FILE_BYTES + 1)
            if len(data) != response["ContentLength"]:
                raise PackageError("asset_changed")
            return data
        finally:
            stream.close()
    local = Path(path)
    if local.absolute() != local.resolve(strict=True) or not local.is_file():
        raise PackageError("invalid_asset")
    with local.open("rb") as stream:
        return stream.read(MAX_FILE_BYTES + 1)


def check_embedded(value, location: str = "course") -> None:
    """Reject unresolved media and expiring URLs in documents and task definitions."""
    if isinstance(value, str):
        if _SIGNED.search(value):
            raise PackageError("signed_url", location)
        return
    if isinstance(value, list):
        for i, child in enumerate(value):
            check_embedded(child, f"{location}[{i}]")
    if not isinstance(value, dict):
        return
    if value.get("type") in ("blockEmbed", "blockLibrary", "blockYoutube", "blockYouTube",
                             "gallery", "imageCompare", "fileCard", "blockH5P"):
        raise PackageError("unsupported_asset", location)
    for field, child in value.items():
        if child and field in ("externalUrl", "unsplash_url", "outlineAttachmentId", "src", "srcset", "fileID",
                               "embedUrl", "imageUrl", "image_url", "videoUrl", "audioUrl",
                               "h5pUrl", "og_image", "avatarUrl"):
            raise PackageError("external_asset", location)
        if field == "sqliteDbPath" and child:
            parse_reference(child)
        if isinstance(child, str):
            if (field == "text" and value.get("type") == "text") or field in {
                "template", "solution_code", "starter_code", "code", "initial_code",
            }:
                continue
            if field in _MARKDOWN_FIELDS:
                for src in markdown_images(child):
                    if not src.startswith(ASSET_PREFIX):
                        raise PackageError("external_asset", location)
                    parse_reference(src)
                continue
            if field == "html" and re.search(r"<(?:img|audio|video|iframe|embed|object|source)\b", child, re.I):
                raise PackageError("external_asset", location)
        check_embedded(child, f"{location}.{field}" if field in {
            "chapters", "activities", "assignment", "tasks", "translations", "questions", "solution"
        } else location)


class _Collector:
    def __init__(self):
        self.activities = set()
        self.data = {}
        self.sources = {}
        self.total = 0

    def add(self, identity: tuple, filename: str, read: Callable[[], bytes]) -> str:
        filename = component(filename)
        if identity not in self.sources:
            try:
                data = read()
            except PackageError:
                raise
            except (OSError, BotoCoreError, ClientError, ValueError, KeyError):
                raise PackageError("missing_asset") from None
            if not data:
                raise PackageError("missing_asset")
            if len(data) > MAX_FILE_BYTES:
                raise PackageError("asset_size")
            key = digest(data)
            if key not in self.data:
                self.total += len(data)
                if self.total > MAX_TOTAL_BYTES or len(self.data) >= MAX_FILES - 2:
                    raise PackageError("package_limit")
                self.data[key] = data
            self.sources[identity] = (key, read)
        return f"{ASSET_PREFIX}{self.sources[identity][0]}/{filename}"

    def file(self, row: dict, field: str, directory: str) -> None:
        if row.get(field):
            name = component(row[field])
            path = f"{directory}/{name}"
            row[field] = self.add(("file", path), name, lambda: _read_file(path))

    def block(self, block: dict, directory: str) -> None:
        folder = BLOCK_DIR.get(block["block_type"])
        if not folder:
            raise PackageError("unsupported_asset", "block")
        meta = block["content"]
        file_id = component(meta["file_id"])
        ext = component(meta["file_format"])
        name = component(f"{file_id}.{ext}")
        path = f"{directory}/dynamic/blocks/{folder}/{component(block['block_uuid'])}/{name}"
        meta["file_id"] = self.add(("file", path), name, lambda: _read_file(path))

    def image(self, metadata, attachment):
        image = get_activity_image(metadata, attachment)
        if not image:
            raise PackageError("missing_asset", "image")
        return self.add(
            ("image", image.object_key), f"image.{_IMAGE_EXTENSION[image.content_type]}",
            lambda: read_outline_image(metadata, attachment, maximum=MAX_FILE_BYTES))

    def markdown(self, text, metadata, root, *, assignment=False):
        parts = root.split("/")
        prefix = f"/api/v1/courses/{parts[4]}/activities/{parts[6]}/outline-images/"
        local = f"/{root}/dynamic/blocks/imageBlock/"
        # An assignment has no images of its own, so it may show a diagram or an image
        # that was uploaded to any lesson of the same course.
        uploaded = re.compile(rf"/{re.escape('/'.join(parts[:5]))}/activities/([^/]+)"
                              r"/dynamic/blocks/imageBlock/(block_[0-9a-f-]+)/([^/]+)")
        for url in set(markdown_images(text)):
            found = uploaded.fullmatch(url)
            image = _STEP_IMAGE.fullmatch(found[3]) if found and assignment else None
            if url.startswith(prefix):
                reference = self.image(metadata, component(url.removeprefix(prefix)))
            elif found and (image or DIAGRAM_NAME.fullmatch(found[3])):
                if found[1] not in self.activities:
                    raise PackageError("external_asset")
                path = url.removeprefix("/")
                name = component(found[3])
                if image:
                    name = f"image.{image[1].replace('jpeg', 'jpg')}"
                reference = self.add(("file", path), name, lambda path=path: _read_file(path))
            elif url.startswith(local):
                folder, _, name = url.removeprefix(local).partition("/")
                path = f"{root}/dynamic/blocks/imageBlock/{folder}/{component(name)}"
                if re.fullmatch(r"block_[0-9a-f-]+", folder) and (image := _STEP_IMAGE.fullmatch(name)):
                    # An uploaded image shown inside a step is packaged like any other inline image.
                    name = f"image.{image[1].replace('jpeg', 'jpg')}"
                elif not re.fullmatch(r"inline_[a-f0-9]{64}", folder):
                    raise PackageError("invalid_asset")
                reference = self.add(("file", path), name, lambda path=path: _read_file(path))
            else:
                raise PackageError("external_asset")
            text = text.replace(url, reference)
        return text

    def rewrite(self, value, blocks: dict, metadata: dict, root: str) -> None:
        if isinstance(value, list):
            for child in value:
                self.rewrite(child, blocks, metadata, root)
        elif isinstance(value, dict):
            if sql := value.get("sqliteDbPath"):
                prefix = root.removeprefix("content/") + "/dynamic/blocks/codePlayground/"
                if not isinstance(sql, str) or not sql.startswith(prefix):
                    raise PackageError("invalid_asset")
                block, _, filename = sql.removeprefix(prefix).partition("/")
                component(block)
                if not component(filename).lower().endswith((".db", ".sqlite", ".sqlite3")):
                    raise PackageError("invalid_asset")
                path = f"content/{sql}"
                value["sqliteDbPath"] = self.add(("file", path), filename, lambda: _read_file(path))
            if value.get("type") == "blockRichMarkdown":
                attrs = value.get("attrs") or {}
                if isinstance(attrs.get("source"), str):
                    attrs["source"] = self.markdown(attrs["source"], metadata, root)
            if value.get("type") in _MEDIA_NODES:
                attrs = value.get("attrs") or {}
                attachment = attrs.pop("outlineAttachmentId", None)
                cached = attrs.get("blockObject")
                if attachment:
                    if not isinstance(attachment, str) or cached or value["type"] != "blockImage":
                        raise PackageError("invalid_asset", "image")
                    attrs["packageImage"] = self.image(metadata, attachment)
                elif isinstance(cached, dict) and cached.get("block_uuid") in blocks:
                    # Drop a stale editor snapshot, including DB ids and old file URLs.
                    attrs["blockObject"] = blocks[cached["block_uuid"]]
                else:
                    raise PackageError("external_asset", "block")
            for child in value.values():
                self.rewrite(child, blocks, metadata, root)

    def finish(self):
        for expected, read in self.sources.values():
            try:
                if digest(read()) != expected:
                    raise PackageError("asset_changed")
            except (OSError, BotoCoreError, ClientError, ValueError, TypeError, KeyError):
                raise PackageError("asset_changed") from None
        return self.data


def collect_assets(course: dict, *, org_uuid: str, metadata: dict[str, dict]) -> dict[str, bytes]:
    collector = _Collector()
    base = f"content/orgs/{component(org_uuid)}/courses/{component(course['course_uuid'])}"
    for field in ("thumbnail_image", "thumbnail_video"):
        collector.file(course, field, f"{base}/thumbnails")
    collector.activities = {a["activity_uuid"] for ch in course["chapters"] for a in ch["activities"]}
    translations = (course.get("translations") or {}).get("activities") or {}
    for index, chapter in enumerate(course["chapters"]):
        collector.file(chapter, "thumbnail_image", f"{base}/thumbnails")
        for number, activity in enumerate(chapter["activities"]):
            uuid = component(activity["activity_uuid"])
            root = f"{base}/activities/{uuid}"
            try:
                if folder := ACTIVITY_DIR.get(activity["activity_type"]):
                    if not (activity.get("content") or {}).get("filename"):
                        raise PackageError("missing_asset")
                    collector.file(activity["content"], "filename", f"{root}/{folder}")
                if assignment := activity.get("assignment"):
                    path = f"{root}/assignments/{component(assignment['assignment_uuid'])}"
                    collector.file(assignment, "solution_file", f"{path}/solution")
                    for task in assignment["tasks"]:
                        task_path = f"{path}/tasks/{component(task['assignment_task_uuid'])}"
                        collector.file(task, "reference_file", task_path)
                blocks = {b["block_uuid"]: b for b in activity.get("blocks", [])}
                for block in blocks.values():
                    collector.block(block, root)
                for doc in (activity, translations.get(uuid)):
                    collector.rewrite(doc, blocks, metadata.get(uuid, {}), root)
                for row, field in assignment_texts(activity.get("assignment"), translations.get(uuid)):
                    row[field] = collector.markdown(row[field], metadata.get(uuid, {}), root, assignment=True)
            except PackageError as exc:
                raise PackageError(exc.code, f"chapters[{index}].activities[{number}]") from None
    check_embedded(course)
    return collector.finish()
