import contextlib
import copy
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import Mock, patch
from uuid import uuid4


DEPLOY = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("outline_course_import", DEPLOY / "import-outline-course.py")
importer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(importer)


def uuid(prefix=""):
    return prefix + str(uuid4())


def node_types(content):
    return [node["type"] for node in content["content"]]


def catalog_image():
    return {"course_uuid": uuid("course_"), "activity_uuid": uuid("activity_"), "attachment_id": uuid(),
            "object_key": "uploads/sample.png", "content_type": "image/png"}


class OutlineAPI:
    def __init__(self):
        self.registry, self.root, self.edition, self.text, self.practice = (uuid() for _ in range(5))
        self.first, self.second, self.exercise, self.ref, self.uploader = (uuid() for _ in range(5))
        self.ref_url = f"/api/attachments.redirect?id={self.ref}"
        self.endpoint = "https://" + "1" * 32 + ".r2.cloudflarestorage.com"
        self.signed = f"{self.endpoint}/outline-originals/uploads/sample.png?X-Amz-Signature=example"
        self.collection = uuid()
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
            if payload["documentId"] == self.text and payload.get("userId") == self.uploader:
                # The target is on the second page of the owning group's attachments.
                ref = self.ref if payload["offset"] else uuid()
                row = {"id": ref, "documentId": self.text, "contentType": "image/png", "size": 7}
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
            activity = {**payload, "id": self.new_id(), "current_version": 1, "activity_uuid": uuid("activity_")}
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


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.outline_api = OutlineAPI()
        self.learnhouse_api = LearnHouseAPI()
        self.api = importer.LearnHouse(self.learnhouse_api, 1, "imagepit")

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
        refs = importer.image_plan.document_images(source)
        self.assertEqual(importer.image_plan.rewrite_content(content, refs), content)

    def test_setext_heading_and_images_in_quotes_and_table_cells(self):
        url = self.outline_api.ref_url
        source = f"見出し\n---\n\n> ![引用]({url})\n\n|A|B|\n|-|-|\n|![1\\|2]({url})|![別]({url})|\n"
        body = importer.activity_content(source)
        self.assertEqual(body["content"][0]["content"][0]["text"], "見出し")
        self.assertEqual(node_types(body).count("blockImage"), 3)
        self.assertEqual(importer.image_plan.rewrite_content(body, importer.image_plan.document_images(source)), body)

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

    def test_verifies_group_owned_attachments_before_using_redirect(self):
        source = self.source()
        outline = importer.Outline(self.outline_api)
        document = source.groups["text"][0].document
        images = outline.attachments(document, [self.outline_api.ref, self.outline_api.ref], self.outline_api.edition)
        self.assertEqual(images, [{"id": self.outline_api.ref, "document_id": self.outline_api.first,
                                   "signedUrl": self.outline_api.signed, "contentType": "image/png", "size": 7}])
        with self.assertRaisesRegex(importer.CourseImportError, "could not verify"):
            outline.attachments(document, [self.outline_api.ref], uuid())

    def test_create_update_and_reorder_preserves_existing_ids_and_visibility(self):
        source = self.source()
        tree, chapters, activities = importer.import_course(self.api, source, self.api.find_course(source.binding))
        self.assertEqual(len(tree["chapters"]), 2)
        self.assertFalse(tree["published"] or tree["public"])
        self.assertFalse(any(row["published"] for row in activities.values()))
        self.assertIn(("PUT", f"/chapters/course/{tree['course_uuid']}/order"),
                      [(method, path) for method, path, _ in self.learnhouse_api.writes])

        # Existing published and manually added content must survive a full order PUT.
        stored = self.learnhouse_api.courses[0]
        stored["public"] = stored["published"] = True
        stored["chapters"].reverse()
        stored["chapters"][1]["activities"][0]["published"] = True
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
        tree2, chapters2, activities2 = importer.import_course(self.api, source, current)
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
        self.assertIn("新しい本文", updated["content"]["content"][1]["attrs"]["source"])
        writes = len(self.learnhouse_api.writes)
        importer.import_course(self.api, source, self.api.find_course(source.binding))
        self.assertEqual(len(self.learnhouse_api.writes), writes)

    def test_aborts_before_activity_put_if_version_or_body_changed(self):
        source = self.source()
        _, _, activities = importer.import_course(self.api, source, None)
        lesson = source.groups["text"][0]
        original = activities[lesson.document["id"]]
        stored = self.learnhouse_api.activities()[0]
        writes = len(self.learnhouse_api.writes)
        for update in ({"current_version": original["current_version"] + 1}, {"content": {"type": "doc", "content": []}}):
            with self.subTest(update=update):
                stored.update(original)
                stored.update(update)
                with self.assertRaisesRegex(importer.CourseImportError, "activity changed"):
                    self.api.activity(stored["chapter_id"], lesson, original)
        self.assertEqual(len(self.learnhouse_api.writes), writes)

    def test_catalog_keeps_other_courses_and_rejects_conflicting_objects(self):
        old, new = catalog_image(), catalog_image()
        current = {"version": 1, "images": [old]}
        imported = {"version": 1, "images": [old, new]}
        self.assertCountEqual(importer.merge_catalog(current, imported)["images"], [old, new])
        imported["images"][0] = {**old, "object_key": "uploads/conflict.png"}
        with self.assertRaisesRegex(importer.CourseImportError, "Conflicting Outline image catalog"):
            importer.merge_catalog(current, imported)

    def test_main_dry_run_only_prints_counts(self):
        env = {"LEARNHOUSE_API_URL": "http://localhost:18032", "LEARNHOUSE_API_TOKEN": "mock",
               "LEARNHOUSE_ORG_ID": "1", "OUTLINE_API_TOKEN": "mock"}
        stdout = io.StringIO()
        with (patch.dict(os.environ, env), patch.object(importer, "Api", side_effect=[self.outline_api, self.learnhouse_api]),
              patch("sys.argv", ["import", self.outline_api.registry, "--dry-run"]), contextlib.redirect_stdout(stdout)):
            importer.main()
        self.assertEqual(self.learnhouse_api.writes, [])
        self.assertEqual(json.loads(stdout.getvalue()), {
            "course": {"create": 1, "update": 0}, "chapters": {"create": 2, "update": 0},
            "activities": {"create": 3, "update": 0}, "images": 1,
        })

    def test_main_writes_planner_input_merged_catalog_and_verified_receipt(self):
        env = {"LEARNHOUSE_API_URL": "http://localhost:18032", "LEARNHOUSE_API_TOKEN": "mock",
               "LEARNHOUSE_ORG_ID": "1", "OUTLINE_API_TOKEN": "mock"}
        s3 = Mock()
        s3.head_object.return_value = {"ContentType": "image/png", "ContentLength": 7}
        existing = catalog_image()
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "existing.json"
            output = Path(directory) / "results"
            catalog.write_text(json.dumps({"version": 1, "images": [existing]}))
            with (patch.dict(os.environ, env), patch.object(importer, "r2_reader", return_value=(self.outline_api.endpoint, s3)),
                  patch.object(importer, "Api", side_effect=[self.outline_api, self.learnhouse_api]),
                  patch("sys.argv", ["import", self.outline_api.registry, "--catalog", str(catalog), "--out", str(output)]),
                  contextlib.redirect_stdout(io.StringIO())):
                importer.main()
            snapshot = json.loads((output / "snapshot.json").read_text())
            receipt = json.loads((output / "receipt.json").read_text())
            merged = json.loads((output / "catalog.json").read_text())
        self.assertEqual(len(snapshot), 3)
        self.assertEqual(receipt["activity_count"], 3)
        self.assertEqual(receipt["course_uuid"], snapshot[0]["course_uuid"])
        self.assertEqual(receipt["activities"][0]["content_sha256"], importer.digest(snapshot[0]["activity_content"]))
        self.assertIn(existing, merged["images"])
        self.assertEqual(len(merged["images"]), 2)
        self.assertNotIn("X-Amz", json.dumps(merged))
        s3.head_object.assert_called_once_with(Bucket="outline-originals", Key="uploads/sample.png")

    def test_http_errors_do_not_disclose_response_or_credential(self):
        api = importer.Api("https://example.invalid", "mock-key")
        error = urllib.error.HTTPError("https://example.invalid", 403, "Denied", {}, io.BytesIO(b"mock-key"))
        with patch.object(api.opener, "open", side_effect=error), self.assertRaises(importer.CourseImportError) as raised:
            api.request("GET", "/courses/")
        self.assertEqual(str(raised.exception), "GET /courses/ returned HTTP 403")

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
            "LEARNHOUSE_OUTLINE_R2_ACCESS_KEY_ID": "learnhouse-outline-r2-access-key-id",
            "LEARNHOUSE_OUTLINE_R2_SECRET_ACCESS_KEY": "learnhouse-outline-r2-secret-access-key",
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
                '#!/bin/sh\nset -eu\n' + ''.join(
                    f'[ "${variable}" = "mock-secret-{service}" ] || exit 8\n'
                    for variable, service in credentials.items()
                ) + '[ "$LEARNHOUSE_OUTLINE_R2_ENDPOINT" = https://example.invalid ]\n'
                    '[ "$#" = 5 ] && [ "$5" = --dry-run ]\n'
            )
            security.chmod(0o700)
            uv.chmod(0o700)
            env = {**os.environ, "PATH": f"{mock_bin}{os.pathsep}{os.environ['PATH']}",
                   "LEARNHOUSE_OUTLINE_R2_ENDPOINT": "https://example.invalid"}
            command = ["sh", "-x", str(DEPLOY / "run-import-outline-course.sh"), "--dry-run"]
            found = subprocess.run(command, env={**env, "MOCK_MISSING": ""}, capture_output=True, text=True)
            self.assertEqual(found.returncode, 0, found.stderr)
            self.assertNotIn("mock-secret", found.stdout + found.stderr)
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
