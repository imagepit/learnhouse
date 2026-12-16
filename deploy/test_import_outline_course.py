import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit
from unittest.mock import Mock, patch
from uuid import uuid4

from botocore.exceptions import ClientError


DEPLOY = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("outline_course_import", DEPLOY / "import-outline-course.py")
importer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(importer)


def uuid(prefix=""):
    return prefix + str(uuid4())


def node_types(content):
    return [node["type"] for node in content["content"]]


def example_fence(example_id, *, source='console.log("確認")', output="確認\n"):
    value = {"id": example_id, "language": "typescript", "source": source, "stdin": "",
             "runtimeVersion": "TypeScript 5.9.3", "output": output}
    signed = importer.outline_exec_pair.read_pair(json.dumps(value, ensure_ascii=False), verify=False)
    return "\n```lh-exec\n" + json.dumps(signed, ensure_ascii=False) + "\n```\n"


def catalog_image(tree, activity, attachment, key):
    return {"course_uuid": tree["course_uuid"], "activity_uuid": activity["activity_uuid"],
            "attachment_id": attachment, "object_key": key, "content_type": "image/png"}


class OutlineAPI:
    def __init__(self):
        self.registry, self.root, self.edition, self.text, self.practice = (uuid() for _ in range(5))
        self.first, self.second, self.exercise, self.ref, self.uploader = (uuid() for _ in range(5))
        self.ref_url = f"/api/attachments.redirect?id={self.ref}"
        self.endpoint = "https://" + "1" * 32 + ".r2.cloudflarestorage.com"
        self.object_key = f"uploads/{uuid()}/{self.ref}/sample.png"
        self.signed = f"{self.endpoint}/outline-originals/{self.object_key}?X-Amz-Signature=example"
        self.collection = uuid()
        self.attachment_owner = self.text
        self.docs = {}
        self.add_doc(self.root, "研修", None)
        self.add_doc(self.edition, "v1系", self.root)
        self.add_doc(self.registry, "コース設定", self.edition)
        self.add_doc(self.text, "テキスト", self.edition)
        self.add_doc(self.practice, "演習", self.edition)
        self.add_doc(self.first, "準備", self.text, f"## 準備\n\n![設定]({self.ref_url})\n\n本文")
        self.add_doc(self.second, "実装", self.text, "## 実装\n\n本文")
        self.add_doc(self.exercise, "演習1", self.practice, "## 演習1\n\n課題")
        self.docs[self.text]["createdBy"] = {"id": self.uploader}
        self.binding = {"schemaVersion": 1, "status": "ready", "courseId": "training", "editionId": "v1",
                        "courseRootDocumentId": self.root, "editionRootDocumentId": self.edition,
                        "chapterOrder": {"text": ["first", "second"], "practice": ["exercise"]},
                        "documents": [
                            {"documentId": self.second, "materialType": "text", "chapterId": "second"},
                            {"documentId": self.first, "materialType": "text", "chapterId": "first"},
                            {"documentId": self.exercise, "materialType": "practice", "chapterId": "exercise"},
                            {"documentId": uuid(), "materialType": "quiz", "chapterId": "quiz"},
                        ]}

    def add_doc(self, doc_id, title, parent, text=""):
        self.docs[doc_id] = {"id": doc_id, "title": title, "text": text, "parentDocumentId": parent,
                             "collectionId": self.collection, "revision": 4, "publishedAt": "2026-12-09"}

    def request(self, method, path, *, payload, redirect=False):
        assert method == "POST"
        if path == "/api/documents.info":
            doc = copy.deepcopy(self.docs[payload["id"]])
            if doc["id"] == self.registry:
                doc["text"] = f"```json\n{json.dumps({'outlineCourse': self.binding})}\n```\n"
            return {"data": doc}
        if path == "/api/attachments.list":
            if payload.get("documentId") == self.attachment_owner and payload.get("userId") == self.uploader:
                # The target is on the second page of the owning group's attachments.
                ref = self.ref if payload["offset"] else uuid()
                row = {"id": ref, "documentId": self.attachment_owner, "contentType": "image/png", "size": "7"}
                return {"data": [row], "pagination": {"total": 2}}
            return {"data": [], "pagination": {"total": 0}}
        assert path == "/api/attachments.redirect" and redirect and payload == {"id": self.ref}
        return self.signed


class LearnHouseAPI:
    def __init__(self):
        self.courses = []
        self.writes = []
        self.next_id = 0

    def new_id(self):
        self.next_id += 1
        return self.next_id

    def activities(self):
        return [row for course in self.courses for chapter in course["chapters"] for row in chapter["activities"]]

    def request(self, method, path, *, query=None, payload=None, form=None, authenticated=True):
        if method != "GET":
            self.writes.append((method, path, copy.deepcopy(payload)))
        if path == "/orgs/slug/imagepit":
            assert not authenticated
            return {"id": 1}
        if path == "/courses/org_slug/imagepit/page/1/limit/100":
            assert query == {"include_unpublished": "true", "org_id": 1}
            return copy.deepcopy(self.courses)
        if path == "/courses/":
            assert method == "POST" and query == {"org_id": 1} and form["public"] == "false"
            course = {**form, "id": self.new_id(), "org_id": 1, "course_uuid": uuid("course_"),
                      "public": False, "published": False, "chapters": [],
                      "extra_metadata": json.loads(form["extra_metadata"])}
            self.courses.append(course)
            return copy.deepcopy(course)

        chapters = [row for course in self.courses for row in course["chapters"]]
        if path == "/chapters/":
            assert method == "POST"
            course = next(row for row in self.courses if row["id"] == payload["course_id"])
            chapter = {**payload, "id": self.new_id(), "chapter_uuid": uuid("chapter_"), "activities": []}
            course["chapters"].append(chapter)
            return copy.deepcopy(chapter)
        if path == "/activities/":
            assert method == "POST" and not payload["published"]
            chapter = next(row for row in chapters if row["id"] == payload["chapter_id"])
            activity = {**payload, "id": self.new_id(), "current_version": 1, "activity_uuid": uuid("activity_"),
                        "course_id": chapter["course_id"]}
            chapter["activities"].append(activity)
            return copy.deepcopy(activity)

        parts = path.strip("/").split("/")
        if parts[0] == "activities":
            activity = next(row for row in self.activities() if row["activity_uuid"] == parts[1])
            if method == "PUT":
                activity.update(payload)
                if "content" in payload:
                    activity["current_version"] += 1
            return copy.deepcopy(activity)
        if parts[0] == "courses":
            course = next(row for row in self.courses if row["course_uuid"] == parts[1])
            if method == "PUT":
                course.update(payload)
            else:
                assert query == {"with_unpublished_activities": "true"}
            return copy.deepcopy(course)
        if len(parts) == 2:
            chapter = next(row for row in chapters if row["id"] == int(parts[1]))
            chapter.update(payload)
            return copy.deepcopy(chapter)

        assert method == "PUT" and parts[:2] == ["chapters", "course"] and parts[3] == "order"
        course = next(row for row in self.courses if row["course_uuid"] == parts[2])
        by_chapter = {row["id"]: row for row in course["chapters"]}
        by_activity = {row["id"]: row for row in self.activities()}
        course["chapters"] = []
        for order in payload["chapter_order_by_ids"]:
            chapter = by_chapter[order["chapter_id"]]
            chapter["activities"] = [by_activity[row["activity_id"]] for row in order["activities_order_by_ids"]]
            course["chapters"].append(chapter)
        return {"success": True}


class TestImport(unittest.TestCase):
    def setUp(self):
        self.outline_api = OutlineAPI()
        self.learnhouse_api = LearnHouseAPI()
        self.api = importer.LearnHouse(self.learnhouse_api, 1, "imagepit")

    def import_source(self, source, current):
        s3 = Mock()
        s3.head_object.return_value = {"ContentType": "image/png", "ContentLength": 7}
        images = importer.prepare_images(importer.Outline(self.outline_api), source, (self.outline_api.endpoint, s3))
        return importer.import_course(self.api, source, current, images)

    def source(self):
        return importer.read_course(importer.Outline(self.outline_api), self.outline_api.registry)

    def test_h2_rich_markdown_and_image_occurrences(self):
        url = self.outline_api.ref_url
        note = f":::note\n本文\n:::\n\n```md\n## コード\n![コード]({url})\n```\n\n"
        source = f"{note}## **見出し**\n\n前 ![図1]({url}) 中 ![図2][pic] 後\n\n[pic]: {url}\n"
        content = importer.activity_content(source)
        self.assertEqual(node_types(content), ["blockRichMarkdown", "heading", "blockRichMarkdown", "blockImage",
                                               "blockRichMarkdown", "blockImage", "blockRichMarkdown"])
        first, heading, before, image1, between, image2, after = content["content"]
        self.assertEqual(first["attrs"]["source"], note)
        self.assertEqual(heading["attrs"], {"level": 2})
        self.assertEqual(heading["content"], [{"type": "text", "text": "見出し", "marks": [{"type": "bold"}]}])
        self.assertEqual(before["attrs"]["source"], "\n前 ")
        self.assertEqual(between["attrs"]["source"], " 中 ")
        self.assertTrue(after["attrs"]["source"].startswith(" 後\n"))
        self.assertEqual([n["attrs"]["alt"] for n in (image1, image2)], ["図1", "図2"])
        self.assertEqual([n["attrs"]["outlineAttachmentId"] for n in (image1, image2)], [self.outline_api.ref] * 2)

    def test_setext_heading_and_images_in_quotes_and_table_cells(self):
        url = self.outline_api.ref_url
        source = f"見出し\n---\n\n> ![引用]({url})\n\n|A|B|\n|-|-|\n|![1\\|2]({url})|![別]({url})|\n"
        body = importer.activity_content(source)
        self.assertEqual(body["content"][0]["content"][0]["text"], "見出し")
        self.assertEqual(node_types(body).count("blockImage"), 3)
        self.assertEqual([node["attrs"]["outlineAttachmentId"] for node in body["content"] if node["type"] == "blockImage"],
                         [self.outline_api.ref] * 3)

    def test_rejects_invalid_chapter_order(self):
        self.outline_api.binding["chapterOrder"]["text"] = ["first", "first"]
        with self.assertRaisesRegex(importer.CourseImportError, r"chapterOrder\.text"):
            self.source()

    def test_source_uses_registered_order_and_omits_quiz(self):
        source = self.source()
        self.assertEqual(source.title, "研修")
        self.assertEqual(list(source.groups), ["text", "practice"])
        self.assertEqual([item.document["id"] for item in source.groups["text"]],
                         [self.outline_api.first, self.outline_api.second])

    def test_exec_examples_stay_intact_across_headings_images_and_reimport(self):
        outline = self.outline_api
        first = example_fence("advance-type-normal", source='// ## 行\r\n// ![画像](https://example.net/img.png)\nconsole.log("確認")')
        second = example_fence("advance-type-empty", output="")
        third = example_fence("async-unrecorded", output=None)
        outline.docs[outline.first]["text"] = f"## 型\n{first}\n![設定]({outline.ref_url})\n\n## 完了\n{second}"
        outline.docs[outline.second]["text"] = f"## 非同期\n{third}\n```ts\nconsole.log(1)\n```\n"
        source = self.source()
        tree, chapters, activities = self.import_source(source, None)
        writes = len(self.learnhouse_api.writes)
        again, _, saved = self.import_source(self.source(), self.api.find_course(source.binding))
        self.assertEqual(again, tree)
        self.assertEqual(saved, activities)
        self.assertEqual(len(self.learnhouse_api.writes), writes)
        self.assertEqual(len(importer.outline_metadata(activities[outline.first])["images"]), 1)
        self.assertEqual([row["activity_uuid"] for row in chapters["text"]["activities"]],
                         [activities[doc]["activity_uuid"] for doc in (outline.first, outline.second)])
        pairs = []
        for doc in (outline.first, outline.second):
            for block in activities[doc]["content"]["content"]:
                if block["type"] == "blockRichMarkdown":
                    pairs.extend(importer.outline_exec_pair.read_examples(block["attrs"]["source"]).values())
        self.assertEqual([pair["output"] for pair in pairs], ["確認\n", "", None])
        self.assertEqual([pair["id"] for pair in pairs], ["advance-type-normal", "advance-type-empty", "async-unrecorded"])
        self.assertIn("// ## 行\n// ![画像]", pairs[0]["source"])

    def test_exec_example_preflight_reports_bad_chapters_before_any_writes(self):
        outline = self.outline_api
        sample = example_fence("types")
        outline.docs[outline.first]["text"] = sample.replace("確認", "変更", 1)
        outline.docs[outline.second]["text"] = example_fence("async").strip().removesuffix("```")
        env = {"LEARNHOUSE_API_URL": "http://localhost:18032", "LEARNHOUSE_API_TOKEN": "mock",
               "LEARNHOUSE_ORG_ID": "1", "OUTLINE_API_TOKEN": "mock"}
        for options in (["--dry-run"], ["--out", "/unused-lh44-receipt"]):
            stderr = io.StringIO()
            with (patch.dict(os.environ, env), patch.object(importer, "Api", side_effect=[self.learnhouse_api, outline]),
                  patch("sys.argv", ["import", outline.registry, *options]), contextlib.redirect_stderr(stderr),
                  self.assertRaises(SystemExit) as exit):
                importer.main()
            self.assertEqual(exit.exception.code, 1)
            self.assertIn(f"text/first ({outline.first}): lh-exec line 2: types: SHA-256", stderr.getvalue())
            self.assertIn(f"text/second ({outline.second}): lh-exec line 1: missing closing fence", stderr.getvalue())
            self.assertEqual(self.learnhouse_api.writes, [])

    def test_exec_example_rejects_split_duplicate_and_missing_fields(self):
        fixture = self.outline_api
        sample = example_fence("types")
        # Moving the image out must not turn its Markdown tail into an example.
        moved_image = sample.replace("```lh-exec", f"![画像]({fixture.ref_url})```lh-exec")
        with self.assertRaisesRegex(ValueError, "split by H2 or image"):
            importer.activity_content(moved_image)
        # A heading inserted inside the fence invalidates the whole pair.
        split_h2 = sample.replace("```lh-exec\n", "```lh-exec\n## H2\n")
        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            importer.activity_content(split_h2)
        with self.assertRaisesRegex(ValueError, "unexpected fields"):
            importer.activity_content(sample.replace('"stdin": "", ', ""))
        with self.assertRaisesRegex(ValueError, "duplicate example ID"):
            importer.activity_content(sample + sample)
        fixture.docs[fixture.first]["text"] = sample
        fixture.docs[fixture.second]["text"] = sample
        with self.assertRaisesRegex(importer.CourseImportError, "duplicate example ID types in text/first"):
            self.source()

    def quiz_source(self):
        return importer.read_quizzes(importer.Outline(self.outline_api), self.outline_api.registry)

    def register_quiz(self, source):
        row = self.outline_api.binding["documents"][-1]
        group = uuid()
        self.outline_api.add_doc(group, "クイズ", self.outline_api.edition)
        self.outline_api.add_doc(row["documentId"], "Git", group, source)
        self.outline_api.binding["chapterOrder"]["quiz"] = [row["chapterId"]]
        return row["documentId"]

    def test_quiz_source_preserves_code_and_reports_unimportable_questions(self):
        question = (
            ":::quiz 問題1\n:::question\nChoose the code.\n\n~~~text\n:::quiz code\n:::\n~~~\n\n:::\n"
            ":::select\n1. `<div>`\n2. hello\n3. bye\n:::\n"
            ":::correct 1,2\nAn explanation with code.\n\n~~~text\n:::\n~~~\n\n:::\n:::\n"
        )
        bad_number = question.replace(":::correct 1,2", ":::correct 4")
        duplicate_number = question.replace(":::correct 1,2", ":::correct 1,1")
        unsupported = question.replace(":::select", ":::text")
        image = question.replace("Choose the code.", "![Image](/api/attachments.redirect?id=sample)")
        document_id = self.register_quiz("\n".join((question, bad_number, duplicate_number, unsupported, image)))
        binding, [quiz] = self.quiz_source()
        self.assertEqual(quiz.document_id, document_id)
        [parsed] = quiz.questions
        self.assertIn(":::quiz code", parsed["prompt"])
        self.assertIn("~~~text\n:::", parsed["solution"])
        self.assertEqual(parsed["response_type"], "multiple")
        self.assertEqual(parsed["options"][0], {"text": "1. <div>", "correct": True})
        self.assertEqual([row["reason"] for row in quiz.skipped], [
            "correct_number_not_in_options", "invalid_correct_numbers",
            "unsupported_question_format", "unsupported_question_image",
        ])
        report = importer.quiz_report({"course_uuid": "course_test", "chapters": []}, [quiz])
        self.assertEqual(report["questions"]["total"], 5)
        self.assertEqual(report["questions"]["create"], 1)
        self.assertEqual(report["questions"]["skipped"], 4)
        self.assertEqual(report["questions"]["formats"]["written"], 1)
        self.assertEqual(binding, {"courseId": "training", "editionId": "v1"})

    def test_quiz_source_requires_order_and_edition_parent(self):
        with self.assertRaisesRegex(importer.CourseImportError, r"chapterOrder\.quiz"):
            self.quiz_source()
        document_id = self.register_quiz("")
        self.outline_api.docs[document_id]["parentDocumentId"] = self.outline_api.text
        with self.assertRaisesRegex(importer.CourseImportError, "outside the edition"):
            self.quiz_source()
        self.outline_api.binding["documents"][0]["documentId"] = document_id
        with self.assertRaisesRegex(importer.CourseImportError, "repeated quiz"):
            self.quiz_source()

    def test_quiz_dry_run_uses_existing_course_without_images_or_writes(self):
        self.register_quiz("")
        source = self.source()
        tree, _, _ = self.import_source(source, None)
        self.learnhouse_api.writes.clear()
        stdout = io.StringIO()
        with patch.object(importer, "Api", side_effect=[self.learnhouse_api, self.outline_api]), \
                patch.object(importer, "prepare_images", side_effect=AssertionError("R2 called")), \
                patch.dict(os.environ, {
                    "LEARNHOUSE_ORG_ID": "1", "LEARNHOUSE_API_URL": "https://learnhouse.example",
                    "LEARNHOUSE_API_TOKEN": "unused", "OUTLINE_API_TOKEN": "unused",
                }), patch("sys.argv", ["import-outline-course.py", self.outline_api.registry, "--quizzes-only", "--dry-run"]), \
                contextlib.redirect_stdout(stdout):
            importer.main()
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["course_uuid"], tree["course_uuid"])
        self.assertEqual(report["quiz_documents"], 1)
        self.assertEqual(report["documents_without_importable_questions"], 1)
        self.assertEqual(report["activities"]["create"], 0)
        self.assertEqual(report["questions"]["total"], 0)
        self.assertEqual(self.learnhouse_api.writes, [])

    def test_verifies_group_owned_attachments_before_using_redirect(self):
        source = self.source()
        outline = importer.Outline(self.outline_api)
        document = source.groups["text"][0].document
        images = outline.attachments(document, [self.outline_api.ref, self.outline_api.ref], self.outline_api.edition)
        self.assertEqual(images, [{"id": self.outline_api.ref, "document_id": self.outline_api.first,
                                   "signedUrl": self.outline_api.signed, "contentType": "image/png", "size": 7}])
        with self.assertRaisesRegex(importer.CourseImportError, "could not verify"):
            outline.attachments(document, [self.outline_api.ref], uuid())

    def test_unassigned_attachment_must_be_referenced_by_a_chapter_in_the_edition(self):
        self.outline_api.attachment_owner = None
        source = self.source()
        outline = importer.Outline(self.outline_api)
        document = source.groups["text"][0].document
        images = outline.attachments(document, [self.outline_api.ref], self.outline_api.edition)
        self.assertEqual([(item["document_id"], item["size"]) for item in images], [(self.outline_api.first, 7)])
        with self.assertRaisesRegex(importer.CourseImportError, "could not verify"):
            outline.attachments(document, [self.outline_api.ref], uuid())

    def test_create_update_and_reorder_preserves_existing_ids_and_visibility(self):
        source = self.source()
        tree, chapters, activities = self.import_source(source, self.api.find_course(source.binding))
        self.assertEqual(len(tree["chapters"]), 2)
        self.assertFalse(tree["published"] or tree["public"])
        self.assertFalse(any(row["published"] for row in activities.values()))
        self.assertTrue(all(row["extra_metadata"]["reader_layout"] == "sections" for row in activities.values()))
        self.assertIn(("PUT", f"/chapters/course/{tree['course_uuid']}/order"),
                      [(method, path) for method, path, _ in self.learnhouse_api.writes])

        # Existing published and manually added content must survive a full order PUT.
        stored = self.learnhouse_api.courses[0]
        stored["public"] = stored["published"] = True
        stored["chapters"].reverse()
        stored["chapters"][1]["activities"][0]["published"] = True
        stored_metadata = stored["chapters"][1]["activities"][0]["extra_metadata"]
        del stored_metadata["reader_layout"]
        stored_metadata["custom"] = "keep"
        other = self.api.chapter(tree["id"], "practice", None)
        stored["chapters"][-1]["extra_metadata"] = None
        manual = {**stored["chapters"][1]["activities"][0], "id": 800, "activity_uuid": uuid("activity_"),
                  "extra_metadata": None}
        stored["chapters"][1]["activities"].append(manual)
        self.outline_api.binding["chapterOrder"]["text"].reverse()
        self.outline_api.docs[self.outline_api.root]["title"] = "更新した研修"
        self.outline_api.docs[self.outline_api.first]["text"] = "## 更新した準備\n\n新しい本文"

        source = self.source()
        current = self.api.find_course(source.binding)
        tree2, chapters2, activities2 = self.import_source(source, current)
        self.assertEqual(tree2["course_uuid"], tree["course_uuid"])
        self.assertEqual(tree2["name"], "更新した研修")
        self.assertTrue(tree2["published"] and tree2["public"])
        self.assertEqual([row["id"] for row in tree2["chapters"]],
                         [chapters["text"]["id"], chapters["practice"]["id"], other["id"]])
        self.assertEqual([row["id"] for row in chapters2["text"]["activities"]],
                         [activities[self.outline_api.second]["id"], activities[self.outline_api.first]["id"], 800])
        self.assertEqual({key: row["activity_uuid"] for key, row in activities2.items()},
                         {key: row["activity_uuid"] for key, row in activities.items()})
        updated = activities2[self.outline_api.first]
        self.assertEqual(updated["current_version"], 2)
        self.assertTrue(updated["published"])
        self.assertEqual(updated["extra_metadata"]["reader_layout"], "sections")
        self.assertEqual(updated["extra_metadata"]["custom"], "keep")
        self.assertEqual(importer.outline_metadata(updated)["images"], {})
        self.assertIn("新しい本文", updated["content"]["content"][1]["attrs"]["source"])
        writes = len(self.learnhouse_api.writes)
        self.import_source(source, self.api.find_course(source.binding))
        self.assertEqual(len(self.learnhouse_api.writes), writes)

    def test_aborts_before_activity_put_if_version_or_body_changed(self):
        source = self.source()
        _, _, activities = self.import_source(source, None)
        lesson = source.groups["text"][0]
        original = activities[lesson.document["id"]]
        stored = self.learnhouse_api.activities()[0]
        writes = len(self.learnhouse_api.writes)
        for update in ({"current_version": original["current_version"] + 1}, {"content": {"type": "doc", "content": []}}):
            with self.subTest(update=update):
                stored.update(original)
                stored.update(update)
                with self.assertRaisesRegex(importer.CourseImportError, "activity changed"):
                    self.api.activity(stored["chapter_id"], lesson, importer.outline_metadata(original)["images"], original)
        self.assertEqual(len(self.learnhouse_api.writes), writes)

    def test_reimport_backfills_image_metadata_without_changing_body_or_version(self):
        source = self.source()
        _, _, activities = self.import_source(source, None)
        original = activities[self.outline_api.first]
        stored = self.learnhouse_api.activities()[0]
        del stored["extra_metadata"]["outline"]["images"]
        self.learnhouse_api.writes.clear()

        _, _, activities = self.import_source(source, self.api.find_course(source.binding))
        restored = activities[self.outline_api.first]
        self.assertEqual(importer.outline_metadata(restored), importer.outline_metadata(original))
        self.assertEqual(importer.activity_state(restored), importer.activity_state(original))
        self.assertEqual(len(self.learnhouse_api.writes), 1)
        self.assertEqual(set(self.learnhouse_api.writes[0][2]), {"extra_metadata"})

        self.learnhouse_api.writes.clear()
        self.import_source(source, self.api.find_course(source.binding))
        self.assertEqual(self.learnhouse_api.writes, [])

    def test_migration_verifies_and_merges_legacy_images_without_touching_content(self):
        tree, _, activities = self.import_source(self.source(), None)
        stored = self.learnhouse_api.activities()[0]
        original_content = copy.deepcopy(stored["content"])
        original_version = stored["current_version"]
        original_outline = {"documentId": self.outline_api.first, "custom": "keep"}
        stored["extra_metadata"] = {"outline": original_outline, "reader_layout": "sections", "other": 7}
        object_key = self.outline_api.object_key.removesuffix(".png")
        legacy = catalog_image(tree, activities[self.outline_api.first], self.outline_api.ref, object_key)
        catalog = {"version": 1, "images": [legacy]}
        writes = len(self.learnhouse_api.writes)
        self.assertEqual(importer.migrate_image_catalog(self.api, catalog, apply=False),
                         {"images": 1, "activities": 1, "pending": 1})
        self.assertEqual(len(self.learnhouse_api.writes), writes)

        self.assertEqual(importer.migrate_image_catalog(self.api, catalog, apply=True),
                         {"images": 1, "activities": 1, "updated": 1})
        self.assertEqual(stored["extra_metadata"], {
            "reader_layout": "sections", "other": 7,
            "outline": {**original_outline, "images": {
                self.outline_api.ref: {"objectKey": object_key, "contentType": "image/png"},
            }},
        })
        self.assertEqual(stored["content"], original_content)
        self.assertEqual(stored["current_version"], original_version)
        self.assertEqual(set(self.learnhouse_api.writes[-1][2]), {"extra_metadata"})
        self.assertEqual(importer.migrate_image_catalog(self.api, catalog, apply=True),
                         {"images": 1, "activities": 1, "updated": 0})
        self.assertEqual(len(self.learnhouse_api.writes), writes + 1)

    def test_migration_rejects_invalid_rows_and_conflicts_before_any_write(self):
        tree, _, activities = self.import_source(self.source(), None)
        stored = self.learnhouse_api.activities()[0]
        stored["extra_metadata"] = None
        first = catalog_image(tree, activities[self.outline_api.first], self.outline_api.ref, self.outline_api.object_key)
        other = uuid()
        second = catalog_image(tree, activities[self.outline_api.second], other, f"uploads/{uuid()}/{other}/image.gif")
        second["content_type"] = "image/gif"
        other_id = activities[self.outline_api.second]["activity_uuid"]
        second_stored = next(row for row in self.learnhouse_api.activities() if row["activity_uuid"] == other_id)
        second_stored["extra_metadata"] = {"outline": {"images": {other: {
            "objectKey": second["object_key"].replace("image.gif", "different.gif"),
            "contentType": "image/gif",
        }}}}
        writes = len(self.learnhouse_api.writes)
        for row, error in [
            (first, "Duplicate"),
            ({**second, "object_key": self.outline_api.object_key}, "Invalid R2 image key"),
            ({**second, "content_type": "image/jpeg"}, "MIME type"),
            (second, "Conflicting"),
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                importer.migrate_image_catalog(self.api, {"version": 1, "images": [first, row]}, apply=True)
        second_stored["course_id"] += 1
        with self.assertRaisesRegex(importer.CourseImportError, "does not belong"):
            importer.migrate_image_catalog(self.api, {"version": 1, "images": [first, second]}, apply=True)
        self.assertIsNone(stored["extra_metadata"])
        self.assertEqual(len(self.learnhouse_api.writes), writes)

    def test_migration_cli_needs_no_r2_or_outline_credentials(self):
        tree, _, activities = self.import_source(self.source(), None)
        legacy = catalog_image(tree, activities[self.outline_api.first], self.outline_api.ref, self.outline_api.object_key)
        env = {"LEARNHOUSE_API_URL": "http://localhost:18032", "LEARNHOUSE_API_TOKEN": "mock", "LEARNHOUSE_ORG_ID": "1"}
        stdout = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "legacy.json"
            catalog.write_text(json.dumps({"version": 1, "images": [legacy]}))
            with (patch.dict(os.environ, env, clear=True), patch.object(importer, "Api", return_value=self.learnhouse_api) as api,
                  patch("sys.argv", ["import", "--migrate-image-catalog", str(catalog)]), contextlib.redirect_stdout(stdout)):
                importer.main()
        api.assert_called_once_with("http://localhost:18032/api/v1", "mock", outline_import=True)
        self.assertEqual(json.loads(stdout.getvalue()), {"images": 1, "activities": 1, "pending": 0})

    def assignment_fixture(self):
        self.import_source(self.source(), None)
        tree = self.learnhouse_api.courses[0]
        rows = tree["chapters"][1]["activities"]
        for kind in ("TYPE_DYNAMIC", "TYPE_ASSIGNMENT"):
            rows.append({"id": self.learnhouse_api.new_id(), "activity_uuid": uuid("activity_"),
                         "course_id": tree["id"], "activity_type": kind})
        self.learnhouse_api.writes.clear()
        return tree, rows, {"document_id": self.outline_api.exercise,
                            "activity_uuid": rows[-1]["activity_uuid"], "label": "課題"}

    def test_assignment_link_order_repeat_and_remove(self):
        tree, rows, link = self.assignment_fixture()
        exercise, extra, assignment = rows
        original = copy.deepcopy(assignment)
        self.outline_api.docs[self.outline_api.exercise]["text"] += "\n\n```text\n課題\n```\n"
        for _ in range(2):
            source = importer.bind_assignments(self.source(), tree, [link])
            saved, _, activities = self.import_source(source, tree)
            self.assertEqual(saved["chapters"][1]["activities"], [exercise, assignment, extra])
            content = activities[self.outline_api.exercise]["content"]["content"][-1]["attrs"]["source"]
            href = f"/course/{tree['course_uuid'][7:]}/activity/{assignment['activity_uuid'][9:]}"
            self.assertIn(f"[課題]({href})", content)
            self.assertIn("```text\n課題\n```", content)
            self.assertEqual(assignment, original)
        self.assertEqual(sum(path.endswith("/order") for _, path, _ in self.learnhouse_api.writes), 1)
        self.assertFalse(any(assignment["activity_uuid"] in path for _, path, _ in self.learnhouse_api.writes))
        saved, _, _ = self.import_source(self.source(), tree)
        self.assertEqual(saved["chapters"][1]["activities"], [exercise, assignment, extra])
        self.assertNotIn("[課題]", str(exercise["content"]))

    def test_two_assignments_follow_document_order_even_with_reversed_config(self):
        tree, rows, link = self.assignment_fixture()
        source = self.source()
        second = uuid()
        source.groups["practice"].append(importer.Lesson(
            {"id": second, "title": "演習2", "text": "課題"}, importer.activity_content("課題")))
        other = dict(rows[-1], id=self.learnhouse_api.new_id(), activity_uuid=uuid("activity_"))
        rows.append(other)
        links = [dict(link, document_id=second, activity_uuid=other["activity_uuid"]), link]
        for duplicate in ([link, dict(link, document_id=second)], [link, dict(links[0], document_id=link["document_id"])]):
            with self.assertRaises(importer.CourseImportError):
                importer.bind_assignments(source, tree, duplicate)
        for _ in range(2):
            bound = importer.bind_assignments(source, tree, links)
            saved, _, activities = self.import_source(bound, tree)
            self.assertEqual([a["id"] for a in saved["chapters"][1]["activities"]],
                             [rows[0]["id"], rows[2]["id"], activities[second]["id"], other["id"], rows[1]["id"]])
        self.assertEqual(sum(path.endswith("/order") for _, path, _ in self.learnhouse_api.writes), 1)

    def test_invalid_assignment_links_stop_before_any_writes(self):
        tree, rows, link = self.assignment_fixture()
        tree["name"] = "変更前"
        tree["chapters"][1]["activities"].append(dict(rows[-1], course_id=999, id=999,
                                                       activity_uuid=uuid("activity_")))
        env = {"LEARNHOUSE_API_URL": "http://localhost:18032", "LEARNHOUSE_API_TOKEN": "mock",
               "LEARNHOUSE_ORG_ID": "1", "OUTLINE_API_TOKEN": "mock"}
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "links.json"
            output = Path(directory) / "receipt"
            for links in ([], [{}], [link, link], [dict(link, document_id=self.outline_api.first)],
                          [dict(link, activity_uuid=uuid("activity_"))], [dict(link, label="欠落")],
                          [dict(link, activity_uuid=rows[1]["activity_uuid"])],
                          [dict(link, activity_uuid=rows[-1]["activity_uuid"])]):
                config.write_text(json.dumps(links))
                with (self.subTest(links=links), patch.dict(os.environ, env),
                      patch.object(importer, "Api", side_effect=[self.learnhouse_api, self.outline_api]),
                      patch("sys.argv", ["import", self.outline_api.registry, "--assignment-links", str(config),
                                         "--out", str(output)]), contextlib.redirect_stderr(io.StringIO()),
                      patch.object(importer, "prepare_images") as images, self.assertRaises(SystemExit) as exc):
                    importer.main()
                self.assertEqual(exc.exception.code, 1)
                images.assert_not_called()
                self.assertFalse(output.exists())
                self.assertEqual(self.learnhouse_api.writes, [])

    def test_assignment_link_requires_unique_plain_paragraph_and_target(self):
        tree, rows, link = self.assignment_fixture()
        for text in ("課題\n\n課題", "# 課題", "[課題](/other)", "> 課題", "説明\n課題", "- 課題"):
            with self.subTest(text=text), self.assertRaises(importer.CourseImportError):
                importer.link_paragraph(text, "課題", "/example")
        with self.assertRaises(importer.CourseImportError):
            json.loads('{"label":"first","label":"second"}', object_pairs_hook=importer.assignment_link_fields)
        rows.append(copy.deepcopy(rows[-1]))
        with self.assertRaises(importer.CourseImportError):
            importer.bind_assignments(self.source(), tree, [link])

    def test_main_dry_run_only_prints_counts(self):
        env = {"LEARNHOUSE_API_URL": "http://localhost:18032", "LEARNHOUSE_API_TOKEN": "mock",
               "LEARNHOUSE_ORG_ID": "1", "OUTLINE_API_TOKEN": "mock"}
        stdout = io.StringIO()
        with (patch.dict(os.environ, env), patch.object(importer, "Api", side_effect=[self.learnhouse_api, self.outline_api]),
              patch("sys.argv", ["import", self.outline_api.registry, "--dry-run"]), contextlib.redirect_stdout(stdout)):
            importer.main()
        self.assertEqual(self.learnhouse_api.writes, [])
        self.assertEqual(json.loads(stdout.getvalue()), {
            "course": {"create": 1, "update": 0}, "chapters": {"create": 2, "update": 0},
            "activities": {"create": 3, "update": 0}, "images": 1,
        })

    def test_main_saves_verified_image_metadata_and_receipt(self):
        env = {"LEARNHOUSE_API_URL": "http://localhost:18032", "LEARNHOUSE_API_TOKEN": "mock",
               "LEARNHOUSE_ORG_ID": "1", "OUTLINE_API_TOKEN": "mock"}
        s3 = Mock()
        s3.head_object.return_value = {"ContentType": "image/png", "ContentLength": 7}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "results"
            with (patch.dict(os.environ, env), patch.object(importer, "r2_reader", return_value=(self.outline_api.endpoint, s3)),
                  patch.object(importer, "Api", side_effect=[self.learnhouse_api, self.outline_api]),
                  patch("sys.argv", ["import", self.outline_api.registry, "--out", str(output)]),
                  contextlib.redirect_stdout(io.StringIO())):
                importer.main()
            receipt = json.loads((output / "receipt.json").read_text())
            self.assertEqual({path.name for path in output.iterdir()}, {"receipt.json"})
        first, *_ = self.learnhouse_api.activities()
        self.assertEqual(receipt["activity_count"], 3)
        self.assertEqual(receipt["activities"][0]["content_sha256"], importer.digest(first["content"]))
        self.assertEqual(receipt["activities"][0]["image_count"], 1)
        self.assertEqual(importer.outline_metadata(first)["images"], {
            self.outline_api.ref: {"objectKey": self.outline_api.object_key, "contentType": "image/png"},
        })
        s3.head_object.assert_called_once_with(Bucket="outline-originals", Key=self.outline_api.object_key)

    def test_main_preflights_all_images_before_any_learnhouse_write(self):
        env = {"LEARNHOUSE_API_URL": "http://localhost:18032", "LEARNHOUSE_API_TOKEN": "mock",
               "LEARNHOUSE_ORG_ID": "1", "OUTLINE_API_TOKEN": "mock"}
        second = uuid()
        self.outline_api.docs[self.outline_api.second]["text"] += f"\n\n![別](/api/attachments.redirect?id={second})"
        endpoint = self.outline_api.endpoint
        key = self.outline_api.object_key
        second_key = f"uploads/{uuid()}/{second}/test.png"
        s3 = Mock()
        s3.head_object.side_effect = [
            {"ContentType": "image/png", "ContentLength": 7},
            {"ContentType": "image/png", "ContentLength": 8},
        ]
        attachments = [
            [{"id": ref, "signedUrl": f"{endpoint}/outline-originals/{object_key}?X-Amz-Signature=example",
              "contentType": "image/png", "size": 7}]
            for ref, object_key in [(self.outline_api.ref, key), (second, second_key)]
        ]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "results"
            with (patch.dict(os.environ, env), patch.object(importer, "r2_reader", return_value=(endpoint, s3)),
                  patch.object(importer, "Api", side_effect=[self.learnhouse_api, self.outline_api]),
                  patch.object(importer.Outline, "attachments", side_effect=attachments),
                  patch("sys.argv", ["import", self.outline_api.registry, "--out", str(output)]),
                  contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error):
                importer.main()
            self.assertEqual(error.exception.code, 1)
            self.assertFalse(output.exists())
        self.assertEqual(s3.head_object.call_count, 2)
        self.assertEqual(self.learnhouse_api.writes, [])

    def test_extensionless_images_check_r2_type_etag_and_signature(self):
        png = b"\x89PNG\r\n\x1a\n"
        attachment = {"id": self.outline_api.ref, "size": len(png), "contentType": "image/png",
                      "signedUrl": self.outline_api.signed.replace(".png?", "?")}
        key = self.outline_api.object_key.removesuffix(".png")
        for mime, header, accepted in [("image/png", png, True), ("image/png", b"GIF89a", False)]:
            s3 = Mock()
            s3.head_object.return_value = {"ContentType": mime, "ContentLength": len(png), "ETag": '"test"'}
            body = io.BytesIO(header)
            s3.get_object.return_value = {"Body": body}
            if accepted:
                self.assertEqual(importer.images.object_metadata(attachment, self.outline_api.endpoint, s3),
                                 {"objectKey": key, "contentType": mime})
            else:
                with self.assertRaisesRegex(ValueError, "image signature"):
                    importer.images.object_metadata(attachment, self.outline_api.endpoint, s3)
            s3.get_object.assert_called_once_with(Bucket="outline-originals", Key=key, Range="bytes=0-15", IfMatch='"test"')
            self.assertTrue(body.closed)

    def test_http_errors_do_not_disclose_response_or_credential(self):
        api = importer.Api("https://example.invalid", "mock-key")
        error = urllib.error.HTTPError("https://example.invalid", 403, "Denied", {}, io.BytesIO(b"mock-key"))
        with patch.object(api.opener, "open", side_effect=error), self.assertRaises(importer.CourseImportError) as raised:
            api.request("GET", "/courses/")
        self.assertEqual(str(raised.exception), "GET /courses/ returned HTTP 403")

    def test_broker_r2_token_is_verified_and_used_for_s3_authentication(self):
        account, token_id = "a" * 32, "b" * 32
        token = "mock-broker-token"
        verify = Mock()
        verify.request.return_value = {"success": True, "result": {"id": token_id, "status": "active"}}
        env = {"CLOUDFLARE_API_TOKEN": f" {token}\n", "CLOUDFLARE_ACCOUNT_ID": account}
        with (patch.dict(os.environ, env, clear=True), patch.object(importer, "Api", return_value=verify) as api,
              patch.object(importer.boto3, "client") as s3):
            endpoint, reader = importer.r2_reader()
        api.assert_called_once_with("https://api.cloudflare.com/client/v4", token)
        verify.request.assert_called_once_with("GET", f"/accounts/{account}/tokens/verify")
        self.assertEqual(endpoint, f"https://{account}.r2.cloudflarestorage.com")
        self.assertIs(reader, s3.return_value)
        options = s3.call_args.kwargs
        self.assertTrue(re.fullmatch(r"[0-9a-f]{32}", options["aws_access_key_id"]) is not None)
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", options["aws_secret_access_key"]) is not None)
        self.assertTrue(options["aws_access_key_id"] == token_id)
        self.assertTrue(options["aws_secret_access_key"] == hashlib.sha256(token.encode()).hexdigest())

    def test_r2_head_signs_the_account_endpoint_with_sigv4_region_auto(self):
        account_host = f"{'a' * 32}.r2.cloudflarestorage.com"
        env = {"LEARNHOUSE_OUTLINE_R2_ENDPOINT": f"https://{account_host}",
               "LEARNHOUSE_OUTLINE_R2_ACCESS_KEY_ID": "b" * 32,
               "LEARNHOUSE_OUTLINE_R2_SECRET_ACCESS_KEY": "c" * 64}

        class RequestCaptured(Exception):
            pass

        def capture(request, **kwargs):
            self.assertEqual(urlsplit(request.url).hostname, account_host)
            self.assertEqual(urlsplit(request.url).path, "/outline-originals/uploads/sample.png")
            authorization = request.headers["Authorization"].decode()
            self.assertTrue(re.search(r"^AWS4-HMAC-SHA256 Credential=[0-9a-f]{32}/\d{8}/auto/s3/aws4_request,",
                                      authorization) is not None)
            signed_headers = authorization.split("SignedHeaders=", 1)[1].split(",", 1)[0].split(";")
            self.assertIn("host", signed_headers)
            raise RequestCaptured

        with patch.dict(os.environ, env, clear=True):
            _, reader = importer.r2_reader()
            reader.meta.events.register_first("before-send.s3.HeadObject", capture)
            with self.assertRaises(RequestCaptured):
                reader.head_object(Bucket="outline-originals", Key="uploads/sample.png")

    def test_r2_diagnostics_runs_rest_then_three_head_requests_without_learnhouse(self):
        account = "a" * 32
        verify = Mock()
        verify.request.side_effect = [200, {"success": True, "result": {"id": "b" * 32, "status": "active"}}]
        s3 = Mock()
        denial = ClientError({"ResponseMetadata": {"HTTPStatusCode": 401}, "Error": {"Message": "mock-private"}},
                             "HeadObject")
        s3.head_object.side_effect = [denial, {"ResponseMetadata": {"HTTPStatusCode": 200}},
                                     {"ResponseMetadata": {"HTTPStatusCode": 200}}]
        env = {"CLOUDFLARE_API_TOKEN": "mock-token", "CLOUDFLARE_ACCOUNT_ID": account}
        stdout = io.StringIO()
        with (patch.dict(os.environ, env, clear=True), patch.object(importer, "Api", return_value=verify) as api,
              patch.object(importer.boto3, "client", return_value=s3),
              patch.object(importer.time, "monotonic", side_effect=[100, 104, 104, 130]),
              patch.object(importer.time, "sleep") as sleep,
              patch("sys.argv", ["import", "--diagnose-r2-object", "uploads/sample.png"]),
              contextlib.redirect_stdout(stdout)):
            importer.main()
        api.assert_called_once_with("https://api.cloudflare.com/client/v4", "mock-token")
        self.assertEqual([mock_call.args for mock_call in verify.request.call_args_list],
                         [("GET", f"/accounts/{account}/r2/buckets/outline-originals"),
                          ("GET", f"/accounts/{account}/tokens/verify")])
        self.assertTrue(verify.request.call_args_list[0].kwargs["status_only"])
        self.assertEqual([mock_call.args for mock_call in sleep.call_args_list], [(26,), (30,)])
        self.assertEqual(s3.head_object.call_count, 3)
        self.assertEqual(stdout.getvalue(), "Cloudflare REST GET HTTP 200\nS3 HeadObject +0s HTTP 401\n"
                         "S3 HeadObject +30s HTTP 200\nS3 HeadObject +60s HTTP 200\n")

    def test_r2_probe_uses_only_head_and_ranged_get(self):
        s3 = Mock()
        s3.head_object.return_value = {"ResponseMetadata": {"HTTPStatusCode": 200}}
        body = Mock()
        s3.get_object.return_value = {"ResponseMetadata": {"HTTPStatusCode": 206}, "Body": body}
        stdout = io.StringIO()
        with (patch.object(importer, "r2_reader", return_value=("", s3)), patch.object(importer, "Api") as api,
              patch("sys.argv", ["import", "--check-r2-object", "uploads/sample.png"]),
              contextlib.redirect_stdout(stdout)):
            importer.main()
        api.assert_not_called()
        s3.head_object.assert_called_once_with(Bucket="outline-originals", Key="uploads/sample.png")
        s3.get_object.assert_called_once_with(Bucket="outline-originals", Key="uploads/sample.png", Range="bytes=0-0")
        body.close.assert_called_once_with()
        self.assertEqual(stdout.getvalue(), "R2 HEAD HTTP 200\nR2 GET HTTP 206\n")

    def test_r2_probe_stops_at_denied_head_and_omits_response_body(self):
        s3 = Mock()
        s3.head_object.side_effect = ClientError({"ResponseMetadata": {"HTTPStatusCode": 403},
                                                  "Error": {"Code": "AccessDenied", "Message": "mock-private"}},
                                                 "HeadObject")
        with self.assertRaisesRegex(importer.CourseImportError, r"^R2 HEAD HTTP 403 \(AccessDenied\)$"):
            importer.check_r2_object(s3, "uploads/sample.png")
        s3.get_object.assert_not_called()

    def test_r2_probe_waits_for_401_to_clear_before_get(self):
        s3 = Mock()
        denial = ClientError({"ResponseMetadata": {"HTTPStatusCode": 401}}, "HeadObject")
        s3.head_object.side_effect = [denial, denial, {"ResponseMetadata": {"HTTPStatusCode": 200}}]
        s3.get_object.return_value = {"ResponseMetadata": {"HTTPStatusCode": 206}, "Body": Mock()}
        with (patch.object(importer.time, "monotonic", side_effect=[100, 100, 110]),
              patch.object(importer.time, "sleep") as sleep, contextlib.redirect_stdout(io.StringIO())):
            importer.check_r2_object(s3, "uploads/sample.png")
        self.assertEqual([call.args for call in sleep.call_args_list], [(10,), (10,)])
        self.assertEqual([call[0] for call in s3.mock_calls], ["head_object"] * 3 + ["get_object"])

    def test_r2_probe_stops_after_120_seconds_of_401(self):
        s3 = Mock()
        s3.head_object.side_effect = ClientError({"ResponseMetadata": {"HTTPStatusCode": 401},
                                                  "Error": {"Code": "401"}}, "HeadObject")
        with (patch.object(importer.time, "monotonic", side_effect=[0, *range(0, 121, 10)]),
              patch.object(importer.time, "sleep") as sleep,
              self.assertRaisesRegex(importer.CourseImportError, r"^R2 HEAD HTTP 401 \(401\)$")):
            importer.check_r2_object(s3, "uploads/sample.png")
        self.assertEqual(s3.head_object.call_count, 13)
        self.assertEqual([call.args for call in sleep.call_args_list], [(10,)] * 12)
        s3.get_object.assert_not_called()

    def test_broker_verification_failure_stops_before_learnhouse_access(self):
        verify = Mock()
        verify.request.side_effect = importer.CourseImportError("Cloudflare token verification returned HTTP 401")
        env = {"CLOUDFLARE_API_TOKEN": "mock-token", "CLOUDFLARE_ACCOUNT_ID": "a" * 32}
        command = ["import", self.outline_api.registry, "--check-r2-object", "uploads/sample.png",
                   "--out", "test-output"]
        stderr = io.StringIO()
        with (patch.dict(os.environ, env, clear=True), patch.object(importer, "Api", return_value=verify) as api,
              patch("sys.argv", command), contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as raised):
            importer.main()
        self.assertEqual(raised.exception.code, 1)
        api.assert_called_once_with("https://api.cloudflare.com/client/v4", "mock-token")
        self.assertIn("returned HTTP 401", stderr.getvalue())

    def test_http_transport_sends_multipart_and_returns_signed_redirect_without_following(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append((self.path, self.headers["Content-Type"], self.headers["Authorization"], body))
                if self.path == "/attachments.redirect":
                    self.send_response(302)
                    self.send_header("Location", self.server.signed_url)
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"created":true}')

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            server.signed_url = origin + "/must-not-request"
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                client = importer.Api(origin, "mock-key")
                created = client.request("POST", "/courses/", query={"org_id": 1}, form={"name": "準備"})
                signed = client.request("POST", "/attachments.redirect", payload={"id": self.outline_api.ref}, redirect=True)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(created, {"created": True})
        self.assertEqual(signed, origin + "/must-not-request")
        self.assertEqual([path for path, _, _, _ in requests], ["/courses/?org_id=1", "/attachments.redirect"])
        self.assertTrue(requests[0][1].startswith("multipart/form-data; boundary="))
        self.assertEqual(requests[0][2], "Bearer mock-key")
        self.assertIn('name="name"\r\n\r\n準備'.encode(), requests[0][3])


class KeychainWrapperTest(unittest.TestCase):
    def test_mock_keychain_passes_credentials_through_environment_and_reports_missing_items(self):
        credentials = {
            "LEARNHOUSE_API_TOKEN": "learnhouse-outline-import-token",
            "OUTLINE_API_TOKEN": "outline-import-read-token",
        }
        with tempfile.TemporaryDirectory() as directory:
            mock_bin = Path(directory)
            security = mock_bin / "security"
            uv = mock_bin / "uv"
            security.write_text(
                '#!/bin/sh\n'
                '[ "$1" = find-generic-password ] && [ "$2" = -s ] && [ "$4" = -a ] && [ "$6" = -w ] || exit 8\n'
                'if [ "$3" = "$MOCK_MISSING" ]; then printf "mock diagnostic\\n" >&2; exit 1; fi\n'
                'printf "mock-secret-%s\\n" "$3"\n'
            )
            uv.write_text(
                '#!/bin/sh\nset -eu\n'
                '[ "$CLOUDFLARE_ACCOUNT_ID" = mock-account ] && [ "$CLOUDFLARE_API_TOKEN" = mock-broker-token ]\n'
                'case "$5" in --check-r2-object|--diagnose-r2-object) '
                '[ "$#" = 6 ] && [ "$6" = uploads/sample.png ]; exit;;\n'
                '--migrate-image-catalog) [ "$#" = 6 ] && [ "$6" = legacy.json ] '
                '&& [ "$LEARNHOUSE_API_TOKEN" = mock-secret-learnhouse-outline-import-token ]; exit;; esac\n'
                + ''.join(
                    f'[ "${variable}" = "mock-secret-{service}" ] || exit 8\n'
                    for variable, service in credentials.items()
                ) + '[ "$#" = 5 ] && [ "$5" = --dry-run ]\n'
            )
            security.chmod(0o700)
            uv.chmod(0o700)
            env = {**os.environ, "PATH": f"{mock_bin}{os.pathsep}{os.environ['PATH']}",
                   "CLOUDFLARE_ACCOUNT_ID": "mock-account", "CLOUDFLARE_API_TOKEN": "mock-broker-token"}
            command = ["sh", "-x", str(DEPLOY / "run-import-outline-course.sh"), "--dry-run"]
            found = subprocess.run(command, env={**env, "MOCK_MISSING": ""}, capture_output=True, text=True)
            self.assertEqual(found.returncode, 0, found.stderr)
            self.assertNotIn("mock-secret", found.stdout + found.stderr)
            for probe_option in ("--check-r2-object", "--diagnose-r2-object"):
                probe = subprocess.run([*command[:-1], probe_option, "uploads/sample.png"],
                                       env={**env, "MOCK_MISSING": "learnhouse-outline-import-token"},
                                       capture_output=True, text=True)
                self.assertEqual(probe.returncode, 0, probe.stderr)
                self.assertNotIn("mock-broker-token", probe.stdout + probe.stderr)
            migration = subprocess.run([*command[:-1], "--migrate-image-catalog", "legacy.json"],
                                       env={**env, "MOCK_MISSING": "outline-import-read-token"},
                                       capture_output=True, text=True)
            self.assertEqual(migration.returncode, 0, migration.stderr)
            self.assertNotIn("mock-secret", migration.stdout + migration.stderr)
            for service in credentials.values():
                with self.subTest(service=service):
                    missing = subprocess.run(command, env={**env, "MOCK_MISSING": service},
                                             capture_output=True, text=True)
                    self.assertEqual(missing.returncode, 1)
                    self.assertEqual(missing.stdout, "")
                    self.assertEqual(missing.stderr.splitlines()[-1], service)
                    self.assertNotIn("mock diagnostic", missing.stderr)
                    self.assertNotIn("mock-secret", missing.stderr)


if __name__ == "__main__":
    unittest.main()
