import copy
import importlib.util
import io
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

SPEC = importlib.util.spec_from_file_location("prepare_images", Path(__file__).with_name("prepare-outline-image-plan.py"))
prepare_images = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare_images)
ENDPOINT = "https://" + "0" * 32 + ".r2.cloudflarestorage.com"


class R2:
    def __init__(self, size=21, mime="image/svg+xml"):
        self.size = size
        self.mime = mime

    def head_object(self, *, Bucket, Key):
        if Bucket != "outline-originals" or Key != "uploads/folder/sample.svg":
            raise AssertionError("unexpected object")
        return {"ContentLength": self.size, "ContentType": self.mime}


class PrepareTest(unittest.TestCase):
    def setUp(self):
        self.image = str(uuid4())
        doc = str(uuid4())
        link = f"/api/attachments.redirect?id={self.image}"
        self.record = {
            "course_uuid": f"course_{uuid4()}",
            "activity_uuid": f"activity_{uuid4()}",
            "activity_version": 3,
            "outline_document": {"id": doc, "revision": 2, "markdown": f"![Original alt]({link})\n\n![Second use]({link})"},
            "activity_content": {"type": "doc", "content": [
                {"type": "blockImage", "attrs": {"unsplash_url": f"https://outline.itpit.net{link}", "size": {"width": 40}}},
                {"type": "codeBlock", "content": [{"type": "text", "text": f"![Literal text]({link})"}]},
                {"type": "blockImage", "attrs": {"unsplash_url": f"https://outline.itpit.net{link}", "alt": "Keep this alt"}},
            ]},
            "attachments": [
                {"id": self.image, "document_id": doc, "contentType": "image/svg+xml", "size": 21,
                 "signedUrl": f"{ENDPOINT}/outline-originals/uploads/folder/sample.svg?X-Amz-Signature=unused"},
            ],
        }

    def test_only_rewrites_matching_image_nodes_and_deduplicates_catalog(self):
        records = [self.record]
        catalog, plan = prepare_images.prepare(records, ENDPOINT, R2())
        self.assertEqual((catalog, plan), prepare_images.prepare(records, ENDPOINT, R2()))
        self.assertEqual(len(catalog["images"]), 1)
        self.assertEqual(plan["counts"][0]["references"], 2)
        first, code, second = plan["activities"][0]["after"]["content"]
        self.assertEqual(first["attrs"], {"outlineAttachmentId": self.image, "size": {"width": 40}, "alt": "Original alt"})
        self.assertEqual(second["attrs"]["alt"], "Keep this alt")
        self.assertEqual(code, self.record["activity_content"]["content"][1])
        self.assertNotIn("X-Amz", str((catalog, plan)))
        migrated = {**self.record, "activity_content": plan["activities"][0]["after"]}
        _, repeat_plan = prepare_images.prepare([migrated], ENDPOINT, R2())
        self.assertEqual(repeat_plan["activities"], [])

    def test_removes_only_the_generated_link_after_its_image(self):
        link = self.record["attachments"][0]["id"]
        href = f"https://outline.itpit.net/api/attachments.redirect?id={link}"
        paragraph = {"type": "paragraph", "content": [
            {"type": "text", "text": "Original alt：Outlineで画像を開く",
             "marks": [{"type": "link", "attrs": {"href": href}}]},
        ]}
        original_link = copy.deepcopy(paragraph)
        original_link["content"][0]["text"] = "原文の参考リンク"
        self.record["activity_content"]["content"].insert(1, paragraph)
        self.record["activity_content"]["content"].append(original_link)
        _, plan = prepare_images.prepare([self.record], ENDPOINT, R2())
        result = plan["activities"][0]["after"]["content"]
        self.assertEqual([n["type"] for n in result], ["blockImage", "codeBlock", "blockImage", "paragraph"])
        self.assertEqual(result[-1], original_link)

    def test_refuses_metadata_for_another_document_or_bucket(self):
        for field, value in [
            ("document_id", str(uuid4())),
            ("signedUrl", f"{ENDPOINT}/wrong/uploads/folder/sample.svg?X-Amz-Signature=unused"),
            ("signedUrl", f"{ENDPOINT}/outline-originals/uploads/%2e%2e/sample.svg?X-Amz-Signature=unused"),
        ]:
            record = copy.deepcopy(self.record)
            record["attachments"][0][field] = value
            with self.assertRaises(ValueError):
                prepare_images.prepare([record], ENDPOINT, R2())

    def test_refuses_missing_or_different_original(self):
        for r2 in [R2(size=22), R2(mime="image/png")]:
            with self.assertRaises(ValueError):
                prepare_images.prepare([self.record], ENDPOINT, r2)
        self.record["outline_document"]["markdown"] = f'~~~\n![Example](/api/attachments.redirect?id={self.image})\n~~~'
        with self.assertRaises(ValueError):
            prepare_images.prepare([self.record], ENDPOINT, R2())

    def test_extensionless_rasters_require_matching_head_and_signature(self):
        for mime, header in [
            ("image/png", b"\x89PNG\r\n\x1a\n"),
            ("image/jpeg", b"\xff\xd8\xff\xe0"),
            ("image/gif", b"GIF87a"),
            ("image/gif", b"GIF89a"),
            ("image/webp", b"RIFF\x00\x00\x00\x00WEBPVP8 "),
        ]:
            with self.subTest(mime=mime, header=header):
                attachment = {**self.record["attachments"][0], "contentType": mime,
                              "signedUrl": f"{ENDPOINT}/outline-originals/uploads/folder/image?X-Amz-Signature=unused"}
                body = io.BytesIO(header + b"\x00" * (21 - len(header)))
                s3 = Mock()
                s3.head_object.return_value = {"ContentLength": 21, "ContentType": mime, "ETag": '"original"'}
                s3.get_object.return_value = {"Body": body}
                snapshot = {**self.record, "attachments": [attachment]}
                catalog, _ = prepare_images.prepare([snapshot], ENDPOINT, s3)
                self.assertEqual(catalog["images"][0]["object_key"], "uploads/folder/image")
                self.assertEqual(catalog["images"][0]["content_type"], mime)
                s3.head_object.assert_called_once_with(Bucket="outline-originals", Key="uploads/folder/image")
                s3.get_object.assert_called_once_with(Bucket="outline-originals", Key="uploads/folder/image",
                                                      Range="bytes=0-15", IfMatch='"original"')
                self.assertTrue(body.closed)

    def test_extensionless_images_reject_unrecognized_or_mismatched_signature(self):
        attachment = {**self.record["attachments"][0], "contentType": "image/png",
                      "signedUrl": f"{ENDPOINT}/outline-originals/uploads/image?X-Amz-Signature=unused"}
        for header in (b"<svg></svg>", b"GIF89a", b"\x89PNG", b"unknown"):
            with self.subTest(header=header):
                body = io.BytesIO(header)
                s3 = Mock()
                s3.head_object.return_value = {"ContentLength": 21, "ContentType": "image/png", "ETag": '"original"'}
                s3.get_object.return_value = {"Body": body}
                with self.assertRaisesRegex(prepare_images.PlanError, "image signature"):
                    prepare_images.object_metadata(attachment, ENDPOINT, s3)
                self.assertTrue(body.closed)

    def test_extensionless_svg_and_head_type_mismatch_do_not_read_object(self):
        attachment = {**self.record["attachments"][0],
                      "signedUrl": f"{ENDPOINT}/outline-originals/uploads/image?X-Amz-Signature=unused"}
        s3 = Mock()
        with self.assertRaisesRegex(prepare_images.PlanError, "Outline attachment MIME type"):
            prepare_images.object_metadata(attachment, ENDPOINT, s3)
        s3.head_object.assert_not_called()
        s3.head_object.return_value = {"ContentLength": 21, "ContentType": "image/jpeg"}
        with self.assertRaisesRegex(prepare_images.PlanError, "R2 image size or MIME type"):
            prepare_images.object_metadata({**attachment, "contentType": "image/png"}, ENDPOINT, s3)
        s3.get_object.assert_not_called()

    def test_rechecks_all_versions_and_content_before_apply(self):
        _, plan = prepare_images.prepare([self.record], ENDPOINT, R2())
        prepare_images.verify_current(plan, [self.record])
        for record in [
            {**self.record, "activity_version": 4},
            {**self.record, "outline_document": {**self.record["outline_document"], "revision": 3}},
            {**self.record, "activity_content": {"type": "doc", "content": []}},
        ]:
            with self.assertRaises(ValueError):
                prepare_images.verify_current(plan, [record])


if __name__ == "__main__":
    unittest.main()
