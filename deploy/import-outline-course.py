#!/usr/bin/env python3
# /// script
# dependencies = ["boto3", "markdown-it-py", "PyYAML"]
# ///
import argparse
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from markdown_it import MarkdownIt
from markdown_it.rules_inline import image as parse_image

import outline_image_import as images
import outline_exec_pair
import outline_quiz_import


CHAPTER_NAMES = {"text": "テキスト", "practice": "演習"}
ACTIVITY_TYPE = {"activity_type": "TYPE_DYNAMIC", "activity_sub_type": "SUBTYPE_DYNAMIC_PAGE"}


class CourseImportError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Api:
    def __init__(self, url, token=None, *, outline_import=False):
        parts = urllib.parse.urlsplit(url)
        local_http = parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "::1"}
        if (not parts.hostname or parts.username or parts.password or parts.query or parts.fragment
                or not (parts.scheme == "https" or local_http)):
            raise CourseImportError("API URL must use HTTPS or a loopback HTTP port-forward")
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        if outline_import:
            self.headers["X-LearnHouse-Outline-Import"] = "1"
        handlers = [urllib.request.ProxyHandler({})] if local_http else []
        self.opener = urllib.request.build_opener(NoRedirect(), *handlers)

    def request(self, method, path, *, query=None, payload=None, form=None, redirect=False,
                authenticated=True, status_only=False):
        url = self.url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = self.headers.copy() if authenticated else {}
        data = None
        if form is not None:
            boundary = uuid4().hex
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
            data = "".join(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
                for key, value in form.items()
            ).encode() + f"--{boundary}--\r\n".encode()
        elif payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode()
        try:
            request = urllib.request.Request(url, headers=headers, method=method, data=data)
            with self.opener.open(request, timeout=30) as response:
                if status_only:
                    return response.status
                if not redirect:
                    return json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                if status_only:
                    return error.code
                location = error.headers.get("Location")
                if redirect and error.code in {302, 303, 307, 308} and location:
                    return location
            raise CourseImportError(f"{method} {path} returned HTTP {error.code}") from None
        except (OSError, ValueError):
            raise CourseImportError(f"{method} {path} failed or returned invalid JSON") from None
        raise CourseImportError(f"{method} {path} did not return an attachment URL")


def record_image_span(state, silent):
    start = state.pos
    matched = parse_image(state, silent)
    if matched and not silent:
        state.tokens[-1].meta["source_span"] = (start, state.pos)
    return matched


MARKDOWN = MarkdownIt("commonmark").enable("table")
MARKDOWN.inline.ruler.at("image", record_image_span)


def registered_course(markdown):
    registries = []
    for token in MARKDOWN.parse(markdown):
        syntax = token.info.strip()
        if token.type != "fence" or token.level or syntax not in {"json", "yaml", "yml"}:
            continue
        if syntax == "json":
            data = json.loads(token.content)
        else:
            import yaml

            try:
                data = yaml.safe_load(token.content)
            except yaml.YAMLError:
                raise CourseImportError("Invalid YAML in the Outline course registry") from None
        if isinstance(data, dict) and "outlineCourse" in data:
            registries.append(data["outlineCourse"])

    if len(registries) != 1:
        raise CourseImportError("Expected one outlineCourse block in the registration document")
    registry = registries[0]
    if registry["schemaVersion"] != 1 or registry["status"] != "ready":
        raise CourseImportError("Outline course registry must have schemaVersion 1 and status ready")
    return registry


def image_node(token):
    src = token.attrGet("src")
    attachment_id = images.outline_attachment_id(src)
    if attachment_id:
        return {"type": "blockImage", "attrs": {"outlineAttachmentId": attachment_id, "alt": token.content}}
    if urllib.parse.urlsplit(src).scheme == "https":
        return {"type": "blockImage", "attrs": {"externalUrl": src, "alt": token.content}}
    raise CourseImportError("Image must reference an Outline attachment or an external HTTPS URL")


def heading_node(children):
    marks = []
    content = []
    mark_types = {"strong": "bold", "em": "italic", "link": "link"}
    for token in children:
        role, _, edge = token.type.rpartition("_")
        if role in mark_types and edge == "open":
            mark = {"type": mark_types[role]}
            if role == "link":
                mark["attrs"] = {"href": token.attrGet("href")}
            marks.append(mark)
        elif role in mark_types and edge == "close":
            marks.pop()
        elif token.type in {"text", "code_inline", "image", "softbreak", "hardbreak"}:
            label = " " if token.type.endswith("break") else token.content
            if label:
                text = {"type": "text", "text": label}
                active_marks = marks + ([{"type": "code"}] if token.type == "code_inline" else [])
                if active_marks:
                    text["marks"] = active_marks
                content.append(text)
    return {"type": "heading", "attrs": {"level": 2}, "content": content}


def inline_positions(token, lines, line_starts, consumed):
    """Map inline parser offsets back to lines that can have list/quote/table syntax."""
    positions = []
    line_index, end_line = token.map
    for part in token.content.split("\n"):
        line = lines[line_index]
        start = consumed[line_index]
        column = line.find(part, start)
        if column >= 0:
            end = column + len(part)
            positions.extend(range(line_starts[line_index] + column, line_starts[line_index] + end))
        else:
            # The table rule removes the escape on literal pipes inside cells.
            pattern = re.escape(part).replace(r"\|", r"(?:\\)?\|")
            match = re.compile(pattern).search(line, start)
            if match is None:
                return None
            end = match.end()
            positions.extend(
                line_starts[line_index] + match.start() + char.start()
                for char in re.finditer(r"\\\||.", match.group())
            )
        consumed[line_index] = end
        positions.append(line_starts[line_index] + end)
        line_index += 1
        if line_index > end_line:
            return None
    return positions


def activity_content(markdown, *, examples=None):
    markdown = markdown.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "\ufffd")
    lines = markdown.split("\n")
    line_starts = [0]
    for line in lines:
        line_starts.append(line_starts[-1] + len(line) + 1)
    nodes = []
    cursor = 0
    consumed = defaultdict(int)

    def append_source(end):
        source = markdown[cursor:end]
        if source.strip():
            nodes.append({"type": "blockRichMarkdown", "attrs": {"source": source}})

    tokens = MARKDOWN.parse(markdown)
    original = outline_exec_pair.read_examples(markdown, tokens)
    for index, token in enumerate(tokens):
        if token.type != "inline":
            continue
        images = [child for child in token.children if child.type == "image"]
        opener = tokens[index - 1]
        if opener.type == "heading_open" and opener.tag == "h2":
            start, end = opener.map
            append_source(line_starts[start])
            nodes.append(heading_node(token.children))
            nodes.extend(image_node(child) for child in images)
            cursor = line_starts[end]
            continue

        positions = inline_positions(token, lines, line_starts, consumed)
        for child in images:
            start, end = child.meta["source_span"]
            if positions is None or positions[start] < cursor:
                raise CourseImportError("Could not locate an image in the Outline Markdown")
            append_source(positions[start])
            nodes.append(image_node(child))
            cursor = positions[end - 1] + 1
    append_source(len(markdown))
    if "lh-exec" in markdown:
        after = {}
        for node in nodes:
            if node["type"] != "blockRichMarkdown":
                continue
            source = node["attrs"]["source"]
            try:
                pairs = outline_exec_pair.read_examples(source)
            except outline_exec_pair.ExecPairError as error:
                raise outline_exec_pair.ExecPairError(f"example split by H2 or image: {error}") from None
            if pairs.keys() & after.keys():
                raise outline_exec_pair.ExecPairError("duplicate example ID after splitting")
            if pairs and len(source.encode("utf-16-le")) // 2 > 100_000:
                raise outline_exec_pair.ExecPairError("RichMarkdown block with an example exceeds 100,000 characters")
            after.update(pairs)
        if after != original:
            raise outline_exec_pair.ExecPairError("example split by H2 or image")
    if examples is not None:
        examples.update(original)
    return {"type": "doc", "content": nodes or [{"type": "paragraph"}]}


class Outline:
    def __init__(self, api, attachment_users=()):
        self.api = api
        self.attachment_users = attachment_users

    @cache
    def document(self, document_id):
        doc = self.api.request("POST", "/api/documents.info", payload={"id": document_id})["data"]
        images.uuid_value(doc["id"])
        if (not doc["publishedAt"] or doc.get("archivedAt") or doc.get("deletedAt")
                or type(doc["revision"]) is not int or doc["revision"] < 1):
            raise CourseImportError("Outline document is not an active published revision")
        return doc

    @cache
    def listed_attachments(self, document_id, user_id):
        query = {"limit": 100, "offset": 0}
        if document_id:
            query["documentId"] = document_id
        if user_id:
            query["userId"] = user_id
        result = {}
        while True:
            response = self.api.request("POST", "/api/attachments.list", payload=query)
            batch = response["data"]
            for attachment in batch:
                if attachment["documentId"] == document_id:
                    result[attachment["id"]] = attachment
                elif document_id:
                    raise CourseImportError("Outline returned attachments for a different document")
            query["offset"] += len(batch)
            if not batch or query["offset"] >= response["pagination"]["total"]:
                return result

    @cache
    def signed_url(self, ref):
        return self.api.request("POST", "/api/attachments.redirect", payload={"id": ref}, redirect=True)

    def attachment_uploaders(self, doc):
        return dict.fromkeys((None, *(doc.get("collaboratorIds") or []), *self.attachment_users,
                              *(doc[key].get("id") for key in ("createdBy", "updatedBy") if doc.get(key))))

    def attachments(self, doc, refs, edition_id):
        missing = set(refs)
        items = {}

        def collect(document_id, users):
            for user_id in users:
                rows = self.listed_attachments(document_id, user_id)
                for ref in missing.intersection(rows):
                    items[ref] = rows[ref]
                missing.difference_update(items)
                if not missing:
                    return

        doc_users = self.attachment_uploaders(doc)
        collect(doc["id"], doc_users)
        if missing and doc.get("parentDocumentId"):
            group = self.document(images.uuid_value(doc["parentDocumentId"]))
            if group["parentDocumentId"] == edition_id and group["collectionId"] == doc["collectionId"]:
                group_users = self.attachment_uploaders(group)
                collect(group["id"], group_users)
                if missing:
                    # Outline can leave pasted images without a documentId.
                    # Only match this chapter's references from its known uploaders.
                    collect(None, dict.fromkeys((*doc_users, *group_users)))
        if missing:
            raise CourseImportError(f"Outline could not verify {len(missing)} image attachments for {doc['id']}")
        records = []
        for ref, item in sorted(items.items()):
            size = item["size"]
            if type(size) is not int and not (isinstance(size, str) and size.isdecimal()):
                raise CourseImportError("Outline returned an invalid attachment size")
            records.append({"id": ref, "document_id": doc["id"], "signedUrl": self.signed_url(ref),
                            "contentType": item["contentType"], "size": int(size)})
        return records


@dataclass
class Lesson:
    document: dict
    content: dict
    following_assignment_id: int | None = None


@dataclass
class SourceCourse:
    title: str
    binding: dict
    edition_document_id: str
    groups: dict[str, list[Lesson]]


def read_registry(outline, registry_id):
    registry_doc = outline.document(registry_id)
    registry = registered_course(registry_doc["text"])
    binding = {key: registry[key] for key in ("courseId", "editionId")}
    if not all(isinstance(value, str) and value.strip() for value in binding.values()):
        raise CourseImportError("Outline courseId and editionId must be nonempty strings")
    root = outline.document(images.uuid_value(registry["courseRootDocumentId"]))
    edition = outline.document(images.uuid_value(registry["editionRootDocumentId"]))
    if (edition["parentDocumentId"] != root["id"] or registry_doc["parentDocumentId"] != edition["id"]
            or len({root["collectionId"], edition["collectionId"], registry_doc["collectionId"]}) != 1):
        raise CourseImportError("Outline course, edition, and registry must be in the same document tree")
    return registry, binding, root, edition


def read_course(outline, registry_id):
    registry, binding, root, edition = read_registry(outline, registry_id)

    groups = {}
    document_ids = set()
    example_documents = {}
    invalid_examples = []
    for kind in CHAPTER_NAMES:
        registered = {}
        for row in registry["documents"]:
            if row["materialType"] != kind:
                continue
            key = row["chapterId"]
            doc_id = images.uuid_value(row["documentId"])
            if key in registered or doc_id in document_ids:
                raise CourseImportError("The Outline course registry contains a repeated chapter or document ID")
            registered[key] = doc_id
            document_ids.add(doc_id)
        order = registry["chapterOrder"].get(kind, [])
        if not isinstance(order, list) or len(order) != len(registered) or set(order) != registered.keys():
            raise CourseImportError(f"Outline chapterOrder.{kind} does not match the registered documents")
        if order:
            docs = [outline.document(registered[key]) for key in order]
            if any(doc["collectionId"] != root["collectionId"] for doc in docs):
                raise CourseImportError("A registered Outline chapter is outside the course collection")
            lessons = []
            for key, doc in zip(order, docs, strict=True):
                examples = {}
                try:
                    content = activity_content(doc["text"], examples=examples)
                except outline_exec_pair.ExecPairError as error:
                    invalid_examples.append(f"{kind}/{key} ({doc['id']}): {error}")
                    continue
                for example_id in examples:
                    previous = example_documents.setdefault(example_id, f"{kind}/{key}")
                    if previous != f"{kind}/{key}":
                        invalid_examples.append(f"{kind}/{key} ({doc['id']}): duplicate example ID {example_id} in {previous}")
                lessons.append(Lesson(doc, content))
            groups[kind] = lessons
    if invalid_examples:
        raise CourseImportError("Invalid lesson examples:\n" + "\n".join(invalid_examples))
    if not groups:
        raise CourseImportError("The Outline course has no registered text or practice chapters")
    return SourceCourse(root["title"], binding, edition["id"], groups)


def read_quizzes(outline, registry_id):
    registry, binding, _, edition = read_registry(outline, registry_id)
    registered = {}
    document_counts = Counter(row["documentId"] for row in registry["documents"])
    for row in registry["documents"]:
        if row["materialType"] != "quiz":
            continue
        key = row["chapterId"]
        doc_id = images.uuid_value(row["documentId"])
        if key in registered or document_counts[doc_id] != 1:
            raise CourseImportError("The Outline registry contains a repeated quiz chapter or document ID")
        registered[key] = doc_id
    order = registry["chapterOrder"].get("quiz", [])
    if not isinstance(order, list) or len(order) != len(registered) or set(order) != registered.keys():
        raise CourseImportError("Outline chapterOrder.quiz does not match the registered quiz documents")

    quizzes = []
    for key in order:
        doc = outline.document(registered[key])
        parent = outline.document(images.uuid_value(doc["parentDocumentId"]))
        if (parent["title"] != "クイズ" or parent["parentDocumentId"] != edition["id"]
                or parent["collectionId"] != edition["collectionId"]
                or doc["collectionId"] != edition["collectionId"]):
            raise CourseImportError(f"Registered quiz document {doc['id']} is outside the edition's クイズ section")
        quizzes.append(outline_quiz_import.parse_quiz(doc))
    return binding, quizzes


def outline_quiz_index(tree):
    return indexed(
        (row for chapter in tree["chapters"] for row in chapter["activities"]),
        lambda row: (
            quiz.get("documentId")
            if isinstance(quiz := (row.get("extra_metadata") or {}).get("outlineQuiz"), dict)
            and quiz.get("activityUuid") == row["activity_uuid"]
            else None
        ),
        "quiz activities",
    )


def quiz_report(tree, quizzes):
    existing = outline_quiz_index(tree)
    activity_counts = {"create": 0, "existing": 0}
    question_counts = Counter({"single": 0, "multiple": 0, "written": 0})
    pending = 0
    already_bound = 0
    skipped = []
    for quiz in quizzes:
        skipped.extend(quiz.skipped)
        question_counts.update(row["format"] for row in quiz.skipped)
        if quiz.questions:
            if quiz.document_id in existing:
                activity_counts["existing"] += 1
                already_bound += len(quiz.questions)
            else:
                activity_counts["create"] += 1
                pending += len(quiz.questions)
        for question in quiz.questions:
            question_counts[question["response_type"]] += 1
    return {
        "course_uuid": tree["course_uuid"],
        "quiz_documents": len(quizzes),
        "documents_without_importable_questions": len(quizzes) - sum(activity_counts.values()),
        "activities": activity_counts,
        "questions": {
            "total": pending + already_bound + len(skipped),
            "formats": question_counts,
            "create": pending,
            "in_existing_activities": already_bound,
            "skipped": len(skipped),
        },
        "skipped": skipped,
    }


def import_quizzes(api, binding, tree, quizzes):
    payload = []
    for quiz in quizzes:
        if not quiz.questions:
            continue
        parts = []
        for i, question in enumerate(quiz.questions, start=1):
            title = question["title"] or f"問題{i}"
            parts.append(f"### {title}\n\n{question['solution']}")
        payload.append({
            "document_id": quiz.document_id, "title": quiz.title, "revision": quiz.revision,
            "solution": "\n\n".join(parts),
            "questions": [
                {key: question[key] for key in ("prompt", "response_type", "options")}
                for question in quiz.questions
            ],
        })
    if not payload:
        return []

    course_uuid = images.uuid_value(tree["course_uuid"], "course_")
    result = api.api.request("POST", f"/activities/outline-quizzes/{course_uuid}", payload={
        "course_id": binding["courseId"], "edition_id": binding["editionId"], "quizzes": payload,
    })
    saved = outline_quiz_index(api.tree(course_uuid))
    by_document = indexed(result, lambda row: row["document_id"], "quiz import receipt")
    if by_document.keys() != {item["document_id"] for item in payload} or any(
        document_id not in saved or saved[document_id]["activity_uuid"] != row["activity_uuid"]
        for document_id, row in by_document.items()
    ):
        raise CourseImportError("LearnHouse did not return all imported quiz activities after the import")
    return result


def outline_metadata(row):
    return (row.get("extra_metadata") or {}).get("outline") or {}


def indexed(rows, value, label):
    index = {}
    for row in rows:
        key = value(row)
        if key is not None:
            if key in index:
                raise CourseImportError(f"Duplicate Outline binding on LearnHouse {label}")
            index[key] = row
    return index


def digest(content):
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def activity_state(row):
    version = row["current_version"]
    if type(version) is not int or version < 1 or not isinstance(row["content"], dict) or row.get("is_locked"):
        raise CourseImportError("LearnHouse did not return an editable activity version and body")
    return version, digest(row["content"])


def order_payload(chapters, activity_ids=None):
    return {"chapter_order_by_ids": [
        {"chapter_id": row["id"], "activities_order_by_ids": [
            {"activity_id": activity_id} for activity_id in (
                activity_ids[row["id"]] if activity_ids is not None
                else [activity["id"] for activity in row["activities"]]
            )
        ]}
        for row in chapters
    ]}


class LearnHouse:
    def __init__(self, api, org_id, org_slug):
        self.api = api
        self.org_id = org_id
        self.org_slug = org_slug

    def tree(self, course_uuid):
        return self.api.request("GET", f"/courses/{course_uuid}/meta", query={"with_unpublished_activities": "true"})

    def find_course(self, binding):
        # The org directory is publicly readable and rejects authenticated API tokens.
        org = self.api.request("GET", f"/orgs/slug/{self.org_slug}", authenticated=False)
        if org["id"] != self.org_id:
            raise CourseImportError("LearnHouse organization ID and slug refer to different organizations")
        matches = []
        page = 1
        while True:
            rows = self.api.request("GET", f"/courses/org_slug/{self.org_slug}/page/{page}/limit/100",
                                    query={"include_unpublished": "true", "org_id": self.org_id})
            matches.extend(row for row in rows if all(
                outline_metadata(row).get(key) == value for key, value in binding.items()
            ))
            if len(rows) < 100:
                break
            page += 1
        if len(matches) > 1:
            raise CourseImportError("Duplicate Outline binding on LearnHouse courses")
        if matches:
            return self.tree(images.uuid_value(matches[0]["course_uuid"], "course_"))
        return None

    def course(self, source, current):
        if current:
            if current["name"] != source.title:
                self.api.request("PUT", f"/courses/{current['course_uuid']}", payload={"name": source.title})
            return current
        return self.api.request("POST", "/courses/", query={"org_id": self.org_id}, form={
            "name": source.title, "description": source.title, "about": source.title, "public": "false",
            "extra_metadata": json.dumps({"outline": source.binding}),
        })

    def chapter(self, course_id, kind, current):
        name = CHAPTER_NAMES[kind]
        if current:
            if current["name"] != name:
                self.api.request("PUT", f"/chapters/{current['id']}", payload={"name": name})
            return current
        return self.api.request("POST", "/chapters/", payload={
            "name": name, "org_id": self.org_id, "course_id": course_id,
            "extra_metadata": {"outline": {"materialType": kind}},
        })

    def activity(self, chapter_id, lesson, image_entries, current):
        name = lesson.document["title"]
        activity_data = {**ACTIVITY_TYPE, "name": name, "content": lesson.content}
        if not current:
            created = self.api.request("POST", "/activities/", payload={
                **activity_data, "chapter_id": chapter_id, "published": False,
                "extra_metadata": {
                    "reader_layout": "sections",
                    "outline": {"documentId": lesson.document["id"], "images": image_entries},
                },
            })
            if any(created[key] != value for key, value in activity_data.items()):
                raise CourseImportError(f"LearnHouse activity creation could not be verified: {created['activity_uuid']}")
            return created
        uuid = images.uuid_value(current["activity_uuid"], "activity_")
        path = f"/activities/{uuid}"
        before = self.api.request("GET", path)
        if (activity_state(current) != activity_state(before)
                or outline_metadata(before).get("documentId") != lesson.document["id"]):
            raise CourseImportError(f"LearnHouse activity changed after planning: {uuid}")
        changes = {key: value for key, value in activity_data.items() if before[key] != value}
        metadata = before["extra_metadata"] or {}
        outline = outline_metadata(before)
        updated_metadata = {**metadata, "outline": {**outline, "images": image_entries}}
        updated_metadata.setdefault("reader_layout", "sections")
        if updated_metadata != metadata:
            changes["extra_metadata"] = updated_metadata
        if not changes:
            return before
        self.api.request("PUT", path, payload=changes)
        after = self.api.request("GET", path)
        if any(after[key] != value for key, value in changes.items()):
            raise CourseImportError(f"LearnHouse activity update could not be verified: {uuid}")
        return after


def target_index(tree):
    chapters = tree["chapters"] if tree else []
    by_kind = indexed(chapters, lambda row: outline_metadata(row).get("materialType"), "chapters")
    by_document = indexed((row for chapter in chapters for row in chapter["activities"]),
                          lambda row: outline_metadata(row).get("documentId"), "activities")
    return by_kind, by_document


def link_paragraph(markdown, label, href):
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tokens = MARKDOWN.parse(markdown)
    matches = [
        token.map[0] for i, token in enumerate(tokens)
        if token.type == "inline" and token.level == 1 and tokens[i - 1].type == "paragraph_open"
        and token.content == label and token.map[1] == token.map[0] + 1
        and len(token.children) == 1 and token.children[0].type == "text"
        and lines[token.map[0]].strip() == label
    ]
    if len(matches) != 1:
        raise CourseImportError(f"Expected one standalone assignment label: {label}")
    lines[matches[0]] = f"[{label}]({href})"
    return "\n".join(lines)


def assignment_link_fields(pairs):
    if len(dict(pairs)) != len(pairs):
        raise CourseImportError("Duplicate assignment link field")
    return dict(pairs)


def bind_assignments(source, current, links):
    if not current or not isinstance(links, list) or not links:
        raise CourseImportError("Assignment links require an existing course and a non-empty JSON array")
    chapters, _ = target_index(current)
    practice = chapters.get("practice")
    if not practice or not source.groups.get("practice"):
        raise CourseImportError("Missing LearnHouse practice chapter")
    lessons = indexed(source.groups["practice"], lambda lesson: lesson.document["id"], "practice documents")
    activities = indexed((a for ch in current["chapters"] for a in ch["activities"]),
                         lambda a: a["activity_uuid"], "activity UUIDs")
    course = images.uuid_value(current["course_uuid"], "course_").removeprefix("course_")
    used = set()
    for link in links:
        if not isinstance(link, dict) or set(link) != {"document_id", "activity_uuid", "label"}:
            raise CourseImportError("Expected document_id, activity_uuid and label in each assignment link")
        doc = images.uuid_value(link["document_id"])
        uuid = images.uuid_value(link["activity_uuid"], "activity_")
        label = link["label"]
        if not isinstance(label, str) or not label.strip() or re.search(r"[\[\]\\\r\n]", label):
            raise CourseImportError("Expected a single plain-text assignment label")
        lesson = lessons.get(doc)
        if not lesson or lesson.following_assignment_id is not None or uuid in used:
            raise CourseImportError(f"Missing practice document or duplicate assignment link: {doc}")
        target = activities.get(uuid)
        if (not target or target not in practice["activities"] or target["course_id"] != current["id"]
                or target["activity_type"] != "TYPE_ASSIGNMENT" or outline_metadata(target)
                or (target.get("extra_metadata") or {}).get("outlineQuiz")):
            raise CourseImportError(f"Expected a manual assignment in this course's practice chapter: {uuid}")
        used.add(uuid)
        href = f"/course/{course}/activity/{uuid.removeprefix('activity_')}"
        content = activity_content(link_paragraph(lesson.document["text"], label, href))
        lessons[doc] = Lesson(lesson.document, content, target["id"])
    return replace(source, groups={**source.groups, "practice": list(lessons.values())})


def dry_run_counts(source, tree):
    by_kind, by_document = target_index(tree)
    lessons = [lesson for group in source.groups.values() for lesson in group]
    chapters = sum(kind in by_kind for kind in source.groups)
    activities = sum(lesson.document["id"] in by_document for lesson in lessons)
    return {
        "course": {"create": int(tree is None), "update": int(tree is not None)},
        "chapters": {"create": len(source.groups) - chapters, "update": chapters},
        "activities": {"create": len(lessons) - activities, "update": activities},
        "images": sum(node["type"] == "blockImage" for lesson in lessons for node in lesson.content["content"]),
    }


def import_course(api, source, current, images_by_document):
    by_kind, by_document = target_index(current)
    course = api.course(source, current)
    course_uuid = images.uuid_value(course["course_uuid"], "course_")
    ordered = {}
    saved_activities = {}
    added = False
    for kind, lessons in source.groups.items():
        chapter = api.chapter(course["id"], kind, by_kind.get(kind))
        ordered[chapter["id"]] = []
        added |= kind not in by_kind
        for lesson in lessons:
            document_id = lesson.document["id"]
            activity = api.activity(
                chapter["id"], lesson, images_by_document[document_id], by_document.get(document_id),
            )
            ordered[chapter["id"]].append(activity["id"])
            if lesson.following_assignment_id is not None:
                ordered[chapter["id"]].append(lesson.following_assignment_id)
            saved_activities[document_id] = activity
            added |= document_id not in by_document

    # The order endpoint unlinks omitted entries. Include the whole current tree.
    chapters = api.tree(course_uuid)["chapters"]
    by_id = {row["id"]: row for row in chapters}
    imported_ids = {activity_id for ids in ordered.values() for activity_id in ids}
    if imported_ids - {row["id"] for chapter in chapters for row in chapter["activities"]}:
        raise CourseImportError("LearnHouse did not return all imported activities in the editable course tree")
    desired = [by_id[chapter_id] for chapter_id in ordered]
    desired.extend(row for row in chapters if row["id"] not in ordered)
    all_activity_ids = {
        chapter["id"]: ordered.get(chapter["id"], []) + [
            row["id"] for row in chapter["activities"] if row["id"] not in imported_ids
        ] for chapter in desired
    }
    expected_order = order_payload(desired, all_activity_ids)
    if added or order_payload(chapters) != expected_order:
        api.api.request("PUT", f"/chapters/course/{course_uuid}/order", payload=expected_order)

    read_back = api.tree(course_uuid)
    if (order_payload(read_back["chapters"]) != expected_order or read_back["name"] != source.title
            or any(outline_metadata(read_back).get(key) != value for key, value in source.binding.items())):
        raise CourseImportError("LearnHouse course or chapter ordering could not be verified after import")
    verified_chapters, verified_activities = target_index(read_back)
    for kind in source.groups:
        if verified_chapters[kind]["name"] != CHAPTER_NAMES[kind]:
            raise CourseImportError(f"LearnHouse chapter name could not be verified: {kind}")
    for document_id, written in saved_activities.items():
        saved = outline_metadata(written)
        row = verified_activities.get(document_id)
        if (row is None or row["activity_uuid"] != written["activity_uuid"]
                or activity_state(row) != activity_state(written)
                or saved.get("documentId") != document_id
                or saved.get("images") != images_by_document[document_id]
                or outline_metadata(row).get("images") != saved["images"]):
            raise CourseImportError(f"LearnHouse activity could not be verified for Outline document {document_id}")
    return read_back, verified_chapters, verified_activities


def prepare_images(outline, source, storage=None):
    by_document = {}
    for lessons in source.groups.values():
        for lesson in lessons:
            refs = [
                node["attrs"]["outlineAttachmentId"]
                for node in lesson.content["content"]
                if node["type"] == "blockImage" and "outlineAttachmentId" in node["attrs"]
            ]
            entries = {}
            if refs:
                if storage is None:
                    storage = r2_reader()
                endpoint, s3 = storage
                for attachment in outline.attachments(lesson.document, refs, source.edition_document_id):
                    entries[attachment["id"]] = wait_for_r2_head(
                        lambda: images.object_metadata(attachment, endpoint, s3),
                    )
            by_document[lesson.document["id"]] = entries
    return by_document


def catalog_activities(catalog):
    if (not isinstance(catalog, dict) or type(catalog.get("version")) is not int
            or catalog["version"] != 1 or not isinstance(catalog.get("images"), list)):
        raise CourseImportError("Invalid Outline image catalog")
    grouped = defaultdict(dict)
    for row in catalog["images"]:
        course = images.uuid_value(row["course_uuid"], "course_")
        activity = images.uuid_value(row["activity_uuid"], "activity_")
        attachment = images.uuid_value(row["attachment_id"])
        entries = grouped[course, activity]
        if attachment in entries:
            raise CourseImportError(f"Duplicate Outline image catalog entry for {activity}")
        entries[attachment] = images.image_entry(attachment, row["object_key"], row["content_type"])
    return grouped


def migrate_image_catalog(api, catalog, *, apply):
    grouped = catalog_activities(catalog)
    courses = {}
    pending = []
    for (course_uuid, activity_uuid), entries in grouped.items():
        if course_uuid not in courses:
            course = api.tree(course_uuid)
            if course["course_uuid"] != course_uuid or course["org_id"] != api.org_id:
                raise CourseImportError(f"Unexpected LearnHouse course or organization: {course_uuid}")
            courses[course_uuid] = course["id"]

        path = f"/activities/{activity_uuid}"
        row = api.api.request("GET", path)
        if row["activity_uuid"] != activity_uuid or row["course_id"] != courses[course_uuid]:
            raise CourseImportError(f"Activity does not belong to {course_uuid}: {activity_uuid}")
        state = activity_state(row)
        metadata = row["extra_metadata"] or {}
        outline = metadata.get("outline")
        if outline is None:
            outline = {}
        if not isinstance(outline, dict) or not isinstance(outline.get("images", {}), dict):
            raise CourseImportError(f"Invalid existing Outline metadata: {activity_uuid}")
        existing = outline.get("images", {})
        if any(ref in existing and existing[ref] != entry for ref, entry in entries.items()):
            raise CourseImportError(f"Conflicting existing Outline image metadata: {activity_uuid}")
        merged = {**existing, **entries}
        if merged != existing:
            updated = {**metadata, "outline": {**outline, "images": merged}}
            pending.append((path, row, state, updated))

    if apply:
        for path, before, state, updated in pending:
            current = api.api.request("GET", path)
            if (current["course_id"] != before["course_id"] or activity_state(current) != state
                    or current["extra_metadata"] != before["extra_metadata"]):
                raise CourseImportError(f"LearnHouse activity changed after planning: {path}")
            api.api.request("PUT", path, payload={"extra_metadata": updated})
            after = api.api.request("GET", path)
            if after["extra_metadata"] != updated or activity_state(after) != state:
                raise CourseImportError(f"LearnHouse image metadata update could not be verified: {path}")

    return {
        "images": sum(map(len, grouped.values())),
        "activities": len(grouped),
        "updated" if apply else "pending": len(pending),
    }


def configure_cloudflare_r2(*, diagnose=False):
    token = os.environ["CLOUDFLARE_API_TOKEN"].strip()
    if not token or any(character.isspace() for character in token):
        raise CourseImportError("Invalid Cloudflare token format")
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    if not re.fullmatch(r"[0-9a-f]{32}", account):
        raise CourseImportError("Invalid Cloudflare account ID")
    api = Api("https://api.cloudflare.com/client/v4", token)
    if diagnose:
        status = api.request("GET", f"/accounts/{account}/r2/buckets/{images.BUCKET}", status_only=True)
        print(f"Cloudflare REST GET HTTP {status}", flush=True)
    verified = api.request("GET", f"/accounts/{account}/tokens/verify")
    result = verified.get("result") or {}
    token_id = result.get("id", "")
    if verified.get("success") is not True or result.get("status") != "active" or not re.fullmatch(r"[0-9a-f]{32}", token_id):
        raise CourseImportError("Cloudflare token verification did not return an active token")
    os.environ.update({
        "LEARNHOUSE_OUTLINE_R2_ENDPOINT": f"https://{account}.r2.cloudflarestorage.com",
        "LEARNHOUSE_OUTLINE_R2_ACCESS_KEY_ID": token_id,
        "LEARNHOUSE_OUTLINE_R2_SECRET_ACCESS_KEY": hashlib.sha256(token.encode()).hexdigest(),
    })


def r2_reader(*, diagnose=False):
    if diagnose or os.environ.get("CLOUDFLARE_API_TOKEN"):
        configure_cloudflare_r2(diagnose=diagnose)
    endpoint = os.environ["LEARNHOUSE_OUTLINE_R2_ENDPOINT"]
    if not images.R2_ENDPOINT.fullmatch(endpoint):
        raise CourseImportError("Invalid R2 endpoint")
    config = Config(signature_version="s3v4", s3={"addressing_style": "path"})
    if diagnose:
        config = config.merge(Config(retries={"total_max_attempts": 1}, connect_timeout=10, read_timeout=10))
    return endpoint, boto3.client(
        "s3", endpoint_url=endpoint, region_name="auto",
        aws_access_key_id=os.environ["LEARNHOUSE_OUTLINE_R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["LEARNHOUSE_OUTLINE_R2_SECRET_ACCESS_KEY"],
        config=config,
    )


def diagnose_r2_object(key):
    start = time.monotonic()
    _, s3 = r2_reader(diagnose=True)
    for offset in (0, 30, 60):
        wait = start + offset - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            response = s3.head_object(Bucket=images.BUCKET, Key=key)
        except ClientError as error:
            response = error.response
        except BotoCoreError:
            response = {}
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode", "no response")
        print(f"S3 HeadObject +{offset}s HTTP {status}", flush=True)


def wait_for_r2_head(head):
    deadline = time.monotonic() + 120
    while True:
        try:
            return head()
        except ClientError as error:
            if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") != 401:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(10, remaining))


def check_r2_object(s3, key):
    def head():
        return wait_for_r2_head(lambda: s3.head_object(Bucket=images.BUCKET, Key=key))

    for method, operation in (
        ("HEAD", head),
        ("GET", lambda: s3.get_object(Bucket=images.BUCKET, Key=key, Range="bytes=0-0")),
    ):
        try:
            response = operation()
        except ClientError as error:
            status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = error.response.get("Error", {}).get("Code", "Unknown")
            if not re.fullmatch(r"[a-zA-Z0-9]{1,40}", code):
                code = "Unknown"
            raise CourseImportError(f"R2 {method} HTTP {status} ({code})") from None
        if method == "GET":
            response["Body"].close()
        print(f"R2 {method} HTTP {response['ResponseMetadata']['HTTPStatusCode']}", flush=True)


def write_json(path, value):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description="Import an Outline course registry into LearnHouse.")
    parser.add_argument("registry", nargs="?", help="Outline course registration document UUID or /doc/ URL")
    parser.add_argument("--org-slug", default="imagepit", help="LearnHouse organization slug")
    parser.add_argument("--outline-attachment-user", action="append", default=[],
                        help="Additional Outline attachment uploader's user UUID (repeatable)")
    parser.add_argument("--out", type=Path, help="New directory for the import receipt")
    parser.add_argument("--apply", action="store_true", help="Write activity metadata when migrating the old catalog")
    parser.add_argument("--dry-run", action="store_true", help="Only count proposed changes and image references")
    probes = parser.add_mutually_exclusive_group()
    probes.add_argument("--assignment-links", type=Path, help="JSON links from practice documents to existing assignments")
    probes.add_argument("--quizzes-only", action="store_true", help="Add confirmation quizzes to the existing course")
    probes.add_argument("--migrate-image-catalog", type=Path, help="Verify or migrate an exported legacy catalog.json")
    probes.add_argument("--check-r2-object", metavar="KEY", help="Check HEAD and ranged GET on an existing outline-originals object")
    probes.add_argument("--diagnose-r2-object", metavar="KEY", help="Record REST bucket and timed S3 HEAD HTTP statuses only")
    args = parser.parse_args()
    if args.apply and not args.migrate_image_catalog:
        parser.error("--apply requires --migrate-image-catalog")
    if args.migrate_image_catalog:
        if args.registry or args.dry_run or args.out:
            parser.error("Use --migrate-image-catalog alone or with --apply")
    elif args.diagnose_r2_object:
        if args.registry or args.dry_run or args.out:
            parser.error("Use --diagnose-r2-object on its own")
    elif args.check_r2_object:
        if args.dry_run or (not args.registry and args.out):
            parser.error("Use --check-r2-object alone or with an import")
    elif not args.registry:
        parser.error("Provide a registry, a legacy catalog, or an R2 check option")
    if args.registry and not args.dry_run and not args.out:
        parser.error("--out is required for an import")
    try:
        if args.diagnose_r2_object:
            diagnose_r2_object(args.diagnose_r2_object)
            return
        storage = None
        if args.check_r2_object:
            storage = r2_reader()
            check_r2_object(storage[1], args.check_r2_object)
            if not args.registry:
                return

        org_id = int(os.environ["LEARNHOUSE_ORG_ID"])
        if org_id < 1 or not re.fullmatch(r"[a-zA-Z0-9-]+", args.org_slug):
            raise CourseImportError("Invalid LearnHouse organization ID or slug")
        api = LearnHouse(
            Api(
                os.environ["LEARNHOUSE_API_URL"].rstrip("/") + "/api/v1",
                os.environ["LEARNHOUSE_API_TOKEN"],
                outline_import=True,
            ),
            org_id, args.org_slug,
        )
        if args.migrate_image_catalog:
            catalog = json.loads(args.migrate_image_catalog.read_text(encoding="utf-8"))
            print(json.dumps(migrate_image_catalog(api, catalog, apply=args.apply)))
            return

        registry_id = args.registry
        if "/" in registry_id:
            match = re.fullmatch(r"/doc/([\w-]+)", urllib.parse.urlsplit(registry_id).path)
            if not match:
                raise CourseImportError("Invalid Outline course registry URL")
            registry_id = match.group(1)
        else:
            images.uuid_value(registry_id)
        outline = Outline(
            Api(os.environ.get("OUTLINE_API_URL", "https://outline.itpit.net"), os.environ["OUTLINE_API_TOKEN"]),
            tuple(images.uuid_value(user) for user in args.outline_attachment_user),
        )
        if args.quizzes_only:
            binding, quizzes = read_quizzes(outline, registry_id)
            current = api.find_course(binding)
            if current is None:
                raise CourseImportError("Import the Outline course before adding its confirmation quizzes")
            report = quiz_report(current, quizzes)
            if not args.dry_run:
                args.out.mkdir(mode=0o700)
                report["imported"] = import_quizzes(api, binding, current, quizzes)
                write_json(args.out / "receipt.json", report)
            print(json.dumps(report, ensure_ascii=False))
            return
        source = read_course(outline, registry_id)
        current = api.find_course(source.binding)
        if args.assignment_links:
            links = json.loads(args.assignment_links.read_text(encoding="utf-8"),
                               object_pairs_hook=assignment_link_fields)
            source = bind_assignments(source, current, links)
        if args.dry_run:
            print(json.dumps(dry_run_counts(source, current)))
            return

        images_by_document = prepare_images(outline, source, storage)
        args.out.mkdir(mode=0o700)
        course, chapters, activities = import_course(api, source, current, images_by_document)
        write_json(args.out / "receipt.json", {
            "course_uuid": course["course_uuid"],
            "chapter_uuids": {kind: row["chapter_uuid"] for kind, row in chapters.items()},
            "activities": [
                {"activity_uuid": row["activity_uuid"], "document_id": document_id,
                 "current_version": row["current_version"], "content_sha256": digest(row["content"]),
                 "image_count": len(outline_metadata(row).get("images") or {})}
                for document_id, row in activities.items()
            ],
            "chapter_count": len(course["chapters"]),
            "activity_count": sum(len(row["activities"]) for row in course["chapters"]),
        })
        print(f"Imported {course['course_uuid']}; verified {len(images_by_document)} activities.")
    except (CourseImportError, images.ImageImportError) as error:
        parser.exit(1, f"Import failed: {error}.\n")
    except KeyError:
        parser.exit(1, "Import failed. Check required environment variables and API response fields.\n")
    except (OSError, TypeError, ValueError, AttributeError, IndexError, BotoCoreError, ClientError):
        parser.exit(1, "Import failed. Check the source, local output, API responses, and R2 read access.\n")


if __name__ == "__main__":
    main()
