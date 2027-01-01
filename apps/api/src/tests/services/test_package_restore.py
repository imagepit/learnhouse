"""Restore the teaching definition and isolate the draft's rows and files."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from botocore.exceptions import ClientError
from sqlalchemy import select

from src.db.courses.activities import Activity, ActivitySubTypeEnum, ActivityTypeEnum
from src.db.courses.assignments import Assignment, AssignmentTask, AssignmentTaskSubmission, AssignmentUserSubmission
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CourseCompletionRule
from src.db.courses.translations import ActivityTranslation
from src.db.resource_authors import ResourceAuthor
from src.db.trail_runs import TrailRun
from src.db.trail_steps import TrailStep
from src.services.courses.activities import code_blanks
from src.services.courses.transfer import package_assets, package_restore, storage_utils
from src.services.courses.transfer.package_check import check_package
from src.services.courses.transfer.package_export import export_package
from src.services.courses.transfer.package_format import PackageError, digest
from src.tests.services.test_package_export import (
    EXPORT_OPTIONS, LESSON_CONTENT, STAMP, TRANSLATED_CONTENT, _blob, _doc, _insert, _paragraph, _unzip, _uuid,
    teaching_course as _teaching_course,
)

teaching_course = _teaching_course


async def _package(db, org, course):
    raw = await export_package(db, org_id=org.id, course_id=course.id, **EXPORT_OPTIONS)
    return check_package(raw, expected_sha256=digest(raw), org_uuid=org.org_uuid)


@pytest.fixture
def draft_storage(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(storage_utils, "is_s3_enabled", lambda: False)


async def test_restore_teaching_definition(db, org, regular_user, teaching_course, draft_storage, monkeypatch):
    source, chapter, lesson, linked, source_task, _, source_files = teaching_course
    org_id, user_id, source_id = org.id, regular_user.id, source.id
    source.public = True
    source.drip_settings = {"enabled": True, "anchor": "fixed_date", "start_date": "2026-01-02", "notify_email": True}
    source_assignment = await db.get(Assignment, source_task.assignment_id)
    source_assignment.due_date = "2026-01-07"
    source_assignment.ai_grading_mode = "AUTO"
    second = await _insert(
        db, Chapter, course_id=source.id, org_id=org.id, chapter_uuid=_uuid("chapter", 3), name="Review",
        thumbnail_image="cover.png",
        drip_rule={"mode": "date", "release_at": "2026-01-06", "available_days": 5, "require_previous": True,
                   "require_chapters": [chapter.chapter_uuid]},
    )
    await _insert(db, CourseChapter, chapter_id=second.id, course_id=source.id, org_id=org.id, order=7, **STAMP)
    hosted = await _insert(
        db, Activity, course_id=source.id, org_id=org.id, activity_uuid=_uuid("activity", 120),
        name="Hosted handout", activity_type=ActivityTypeEnum.TYPE_DOCUMENT,
        activity_sub_type=ActivitySubTypeEnum.SUBTYPE_DOCUMENT_PDF, content={"filename": "work.pdf"}, **STAMP,
    )
    await _insert(db, ChapterActivity, activity_id=hosted.id, chapter_id=second.id, course_id=source.id,
                  org_id=org.id, order=4, **STAMP)
    source_files[f"content/orgs/{org.org_uuid}/courses/{source.course_uuid}/activities/{hosted.activity_uuid}/documentpdf/work.pdf"] = b"handout"
    href = f"https://example.invalid/orgs/example/course/{source.course_uuid}/activity/{lesson.activity_uuid}?lang=en#work"
    linked.content = _doc(_paragraph("Read this", [{"type": "link", "attrs": {"href": href}}]), linked.content["content"][1])
    await db.commit()

    package = await _package(db, org, source)
    assert {"setting": "ai_grading", "chapter": 1, "activity": 3} in package.summary["review_items"]
    assert "auto_grading" in package.summary["review"] and "calendar" in package.summary["review"]
    original = deepcopy(package.course)
    ids, files = {}, []
    monkeypatch.setattr(package_assets, "_read_file", lambda key: Path(key).read_bytes())
    monkeypatch.setattr(package_assets, "read_outline_image", lambda *args, **kwargs: pytest.fail("old backend read"))
    draft = await package_restore.create_draft(db, package, org_id=org_id, user_id=user_id,
                                               name="Restored training", ids=ids, files=files)
    assert package.course == original
    assert draft.course_uuid == ids[source.course_uuid] != source.course_uuid
    assert draft.name == "Restored training" and not draft.public and not draft.published
    assert draft.extra_metadata == {"package_restore": {"public": True, "published": True}}
    author = (await db.execute(select(ResourceAuthor).where(ResourceAuthor.resource_uuid == draft.course_uuid))).scalar_one()
    assert (author.user_id, author.authorship, author.authorship_status) == (user_id, "CREATOR", "ACTIVE")
    assert draft.drip_settings == {"enabled": True, "anchor": "enrollment", "start_date": None, "notify_email": False}
    rule = (await db.execute(select(CourseCompletionRule).where(CourseCompletionRule.course_id == draft.id))).scalar_one()
    assert rule.required_assignment_uuids == [ids[source_assignment.assignment_uuid]]
    assert rule.locked_at is None

    _, snapshot, assets = _unzip(await export_package(db, org_id=org_id, course_id=draft.id, **EXPORT_OPTIONS))
    assert assets == package.assets
    first, review = snapshot["chapters"]
    assert [first["order"], review["order"]] == [1, 7]
    assert first["drip_rule"]["delay_days"] == 2
    assert review["drip_rule"] == {"mode": "immediate", "release_at": None, "available_days": 5, "require_previous": True,
                                   "require_chapters": [ids[chapter.chapter_uuid]]}
    assert review["activities"][0]["order"] == 4
    assert _blob(review["activities"][0]["content"]["filename"], assets) == (b"handout", "work.pdf")

    native, outline, assessed, numeric, distributed, *_ = first["activities"]
    assert not outline["published"] and assessed["published"]
    link = native["content"]["content"][0]["content"][0]["marks"][0]["attrs"]["href"]
    assert link == f"https://example.invalid/orgs/example/course/{draft.course_uuid.removeprefix('course_')}/activity/{ids[lesson.activity_uuid].removeprefix('activity_')}?lang=en#work"
    existing = native["blocks"][0]
    assert existing["block_uuid"] == ids[original["chapters"][0]["activities"][0]["blocks"][0]["block_uuid"]]
    assert _blob(existing["content"]["file_id"], assets) == (b"native image", "figure.png")
    translated = snapshot["translations"]["activities"][outline["activity_uuid"]]["en"]
    for content, expected in ((outline["content"], LESSON_CONTENT), (translated["content"], TRANSLATED_CONTENT)):
        attrs = content["content"][1]["attrs"]
        assert list(attrs) == ["blockObject"]
        obj = attrs["blockObject"]
        assert obj["block_uuid"] not in ids.values()
        assert _blob(obj["content"]["file_id"], assets) == (expected, "image.png")
    assert len(outline["blocks"]) == 2

    assignment = assessed["assignment"]
    code, quiz, form = assignment["tasks"]
    assert assignment["due_date"] is None and assignment["ai_grading_mode"] == "OFF"
    assert not assignment["auto_grading"] and assignment["pass_threshold_percentage"] == 70
    assert assignment["ai_grading_task_instructions"] == {code["assignment_task_uuid"]: "Check behavior"}
    assert assignment["solution_reveal"] == "AFTER_GRADING"
    assert quiz["contents"]["questions"][0]["options"][0]["optionUUID"] != "quiz-option"
    assert quiz["contents"]["questions"][0]["options"][0]["assigned_right_answer"] is True
    assert form["contents"]["questions"][0]["blanks"][0]["blankUUID"] != "form-blank"
    assert form["contents"]["questions"][0]["blanks"][0]["correctAnswer"] == "red"
    assert numeric["assignment"]["tasks"][0]["contents"] == {
        "prompt": "Distance", "correct_value": 8.5, "tolerance": 0.25, "unit": "m",
    }
    assert numeric["assignment"]["auto_grading"]
    stored_code = (await db.execute(select(AssignmentTask).where(
        AssignmentTask.assignment_task_uuid == code["assignment_task_uuid"]
    ))).scalar_one().contents
    assert stored_code["template"] == "{{" + ids[(code["assignment_task_uuid"], "blank", "value")] + "}}"
    assert stored_code["version_salt"] != "excluded-salt"
    assert stored_code["version"] == code_blanks.validate_definition(stored_code, 80, previous=stored_code)["version"]
    assert stored_code["solution_code"] == "const value = 42"
    assert stored_code["test_cases"][3]["hidden"] and stored_code["test_cases"][3]["id"] == ids[(code["assignment_task_uuid"], "test", "check-3")]
    language = snapshot["translations"]["activities"][assessed["activity_uuid"]]["en"]
    assert language["extra"]["tasks"][code["assignment_task_uuid"]]["contents"]["explanation"] == "Translated explanation"
    peer = assignment["peer_review"]
    assert peer["review_due_date"] is None and peer["enabled"] is True
    assert peer["calibration_samples"][0]["scores"] == {ids["criterion"]: ids["pass"]}
    assert peer["rubric"][0]["levels"][0]["points"] == 2
    assert _blob(assignment["solution_file"], assets) == (b"answer PDF", "answer.pdf")
    assert _blob(distributed["assignment"]["tasks"][0]["reference_file"], assets) == (b"exercise ZIP 0", "practice.zip")
    assert any(f"/assignments/{assignment['assignment_uuid']}/solution/answer.pdf" in key for key in files)
    assert any("/assignments/assignment_" in key and "/tasks/assignmenttask_" in key and key.endswith("/practice.zip") for key in files)

    for model in (AssignmentTaskSubmission, TrailRun, TrailStep):
        assert not (await db.execute(select(model).where(model.course_id == draft.id))).scalars().all()
    assert (await db.execute(select(AssignmentUserSubmission.grade))).scalars().all() == [91]
    assert (await db.execute(select(AssignmentTaskSubmission.task_submission))).scalars().all() == [
        {"code": "excluded-learner-code"},
    ]
    assert (await db.get(Activity, lesson.id)).extra_metadata["outline"]["documentId"] == "synthetic-outline-origin"
    draft_id = draft.id
    await db.rollback()
    await package_restore.remove_draft_files(files)
    assert await db.get(Course, draft_id) is None and await db.get(Course, source_id) is not None
    assert all(not Path(key).exists() for key in files)


async def test_restore_segments_and_fresh_second_copy(db, org, regular_user, teaching_course, draft_storage):
    _, _, _, _, _, source, _ = teaching_course
    source.slug = "teaching-source"
    foreign_activity = f"/course/{source.slug}/activity/{_uuid('activity', 2001)}"
    source.description = f"See /course/{source.slug}. External: {foreign_activity}"
    package = await _package(db, org, source)
    ids1, ids2 = {}, {}
    first = await package_restore.create_draft(db, package, org_id=org.id, user_id=regular_user.id,
                                               name="First", ids=ids1, files=[])
    second = await package_restore.create_draft(db, package, org_id=org.id, user_id=regular_user.id,
                                                name="Second", ids=ids2, files=[])
    assert set(ids1) == set(ids2) and not set(ids1.values()) & set(ids2.values())
    assert first.description.startswith(f"See /course/{first.course_uuid.removeprefix('course_')}.")
    assert first.description.endswith(foreign_activity)
    assert not (await db.execute(select(CourseCompletionRule).where(
        CourseCompletionRule.course_id.in_([first.id, second.id])
    ))).scalars().all()
    row = (await db.execute(select(ActivityTranslation).where(ActivityTranslation.course_id == second.id))).scalar_one()
    assert row.content == _doc(_paragraph("Translated standalone page"))
    assert row.source_version == 1


async def test_restore_rejects_foreign_org_and_invalid_definition(db, org, other_org, regular_user, teaching_course):
    source, _, _, _, _, second, _ = teaching_course
    package = await _package(db, org, source)
    with pytest.raises(PackageError, match="organization_mismatch"):
        await package_restore.create_draft(db, package, org_id=other_org.id, user_id=regular_user.id,
                                           name="Foreign", ids={}, files=[])
    code = package.course["chapters"][0]["activities"][2]["assignment"]["tasks"][0]["contents"]
    code["blanks"][0]["answer"] = ""
    files = []
    with pytest.raises(PackageError, match="invalid_definition"):
        await package_restore.create_draft(db, package, org_id=org.id, user_id=regular_user.id,
                                           name="Invalid", ids={}, files=files)
    assert files == []
    invalid = replace(package, course=deepcopy(package.course))
    invalid.course["chapters"][0]["activities"][2]["assignment"]["tasks"][0]["assignment_type"] = "QUIZ"
    with pytest.raises(PackageError, match="assignment.tasks"):
        await package_restore.create_draft(db, invalid, org_id=org.id, user_id=regular_user.id,
                                           name="Wrong task kind", ids={}, files=[])

    package = await _package(db, org, second)
    entry = next(iter(package.course["translations"]["activities"].values()))["en"]
    entry["segments"] = {}
    with pytest.raises(PackageError, match="translations.activities.segments"):
        await package_restore.create_draft(db, package, org_id=org.id, user_id=regular_user.id,
                                           name="Incomplete translation", ids={}, files=[])


def test_asset_planning_rejects_conflicting_file_names():
    first, second = digest(b"one"), digest(b"two")
    assets = package_restore._DraftAssets({first: b"one", second: b"two"})
    assert assets.file(f"package://assets/{first}/name", "root") == "name"
    with pytest.raises(PackageError, match="duplicate_asset_name"):
        assets.file(f"package://assets/{second}/name", "root")
    with pytest.raises(PackageError, match="invalid_asset"):
        assets.block({"block_type": "BLOCK_IMAGE", "block_uuid": "block_new",
                      "content": {"file_id": f"package://assets/{first}/no-extension"}}, "root")


async def test_failed_storage_write_never_tracks_existing_file(draft_storage):
    data = b"new payload"
    checksum = digest(data)
    assets = package_restore._DraftAssets({checksum: data})
    for name in ("one", "two"):
        assets.file(f"package://assets/{checksum}/{name}.pdf", "content")
    existing = Path("content/two.pdf")
    existing.parent.mkdir()
    existing.write_bytes(b"existing file")
    files = []
    with pytest.raises(PackageError, match="storage_write_failed"):
        await package_restore._write_files(assets, files)
    assert files == ["content/one.pdf"]
    await package_restore.remove_draft_files(files)
    assert not Path(files[0]).exists()
    assert existing.read_bytes() == b"existing file"


async def test_local_cleanup_refuses_symlinks_and_continues(draft_storage):
    protected = Path("protected")
    protected.write_bytes(b"other draft")
    link = Path("symlink")
    link.symlink_to(protected)
    owned = Path("owned")
    owned.write_bytes(b"this draft")
    with pytest.raises(PackageError, match="storage_cleanup_failed"):
        await package_restore.remove_draft_files([str(link), str(owned)])
    assert protected.read_bytes() == b"other draft" and not owned.exists()


async def test_s3_restore_uses_exclusive_private_writes_and_exact_cleanup(monkeypatch):
    class S3:
        def __init__(self):
            self.objects = {"content/stays.pdf": b"another draft"}

        def head_object(self, *, Bucket, Key):
            return {"Metadata": self.metadata if Key.endswith("timeout.pdf") else {}}

        def put_object(self, *, Bucket, Key, Body, IfNoneMatch, ContentType, Metadata):
            assert Bucket == "drafts" and IfNoneMatch == "*" and ContentType == "application/pdf"
            if Key in self.objects:
                raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
            self.objects[Key] = Body
            self.metadata = Metadata
            if Key.endswith("timeout.pdf"):
                raise TimeoutError

        def delete_object(self, *, Bucket, Key):
            assert Bucket == "drafts"
            self.objects.pop(Key, None)

    client = S3()
    monkeypatch.setattr(storage_utils, "is_s3_enabled", lambda: True)
    monkeypatch.setattr(storage_utils, "get_storage_client", lambda: client)
    monkeypatch.setattr(storage_utils, "get_s3_bucket_name", lambda: "drafts")
    checksum = digest(b"PDF")
    assets = package_restore._DraftAssets({checksum: b"PDF"})
    for name in ("restored", "stays"):
        assets.file(f"package://assets/{checksum}/{name}.pdf", "content")
    files = []
    with pytest.raises(PackageError, match="storage_write_failed"):
        await package_restore._write_files(assets, files)
    assert files == ["content/restored.pdf"]
    await package_restore.remove_draft_files(files)
    assert client.objects == {"content/stays.pdf": b"another draft"}
    assets = package_restore._DraftAssets({checksum: b"PDF"})
    assets.file(f"package://assets/{checksum}/timeout.pdf", "content")
    pending = []
    with pytest.raises(PackageError, match="storage_write_failed"):
        await package_restore._write_files(assets, pending)
    assert pending == ["content/timeout.pdf"]
    await package_restore.remove_draft_files(pending)
    assert client.objects == {"content/stays.pdf": b"another draft"}


async def test_cancelled_storage_write_settles_before_cleanup():
    started, continue_write = Event(), Event()
    files = []

    class Writer:
        def write(self, recorded):
            started.set()
            if continue_write.wait(5):
                recorded.append("content/finished.pdf")

    restoring = asyncio.create_task(package_restore._write_files(Writer(), files))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        restoring.cancel()
        await asyncio.sleep(0)
        assert not restoring.done()
    finally:
        continue_write.set()
    with pytest.raises(asyncio.CancelledError):
        await restoring
    assert files == ["content/finished.pdf"]


async def _source_archive(db, org, source):
    from src.services.courses.transfer.package_export import export_package
    from src.tests.services.test_package_export import EXPORT_OPTIONS

    return await export_package(db, org_id=org.id, course_id=source.id, **EXPORT_OPTIONS)


async def test_preflight_has_no_side_effects_and_rejects_unknown_or_unsafe_files(
    db, org, teaching_course, monkeypatch,
):
    import io
    import warnings
    from zipfile import ZIP_DEFLATED, ZipFile

    import pytest
    from sqlalchemy import func, select

    from src.db.courses.courses import Course
    from src.services.courses.transfer import package_check as check
    from src.services.courses.transfer.package_format import PackageError, canonical, digest

    raw = await _source_archive(db, org, teaching_course[0])
    before = (await db.execute(select(func.count(Course.id)))).scalar()
    package = check.check_package(raw, expected_sha256=digest(raw), org_uuid=org.org_uuid)
    assert package.summary["counts"] == dict(
        chapters=1, activities=8, assignments=6, tasks=11, required=1, assets=len(package.assets), languages=1)
    assert "grades" in package.summary["excluded"]
    assert "external_grading" in package.summary["review"]
    assert (await db.execute(select(func.count(Course.id)))).scalar() == before
    with ZipFile(io.BytesIO(raw)) as z:
        source = [(k, z.read(k)) for k in z.namelist()]

    def reject(data, reason, **kw):
        with pytest.raises(PackageError) as exc:
            check.check_package(data, expected_sha256=kw.get("sha", digest(data)), org_uuid=kw.get("org", org.org_uuid))
        assert exc.value.code == reason

    def pack(items, method=0):
        stream = io.BytesIO()
        with warnings.catch_warnings(), ZipFile(stream, "w", method) as z:
            warnings.simplefilter("ignore", UserWarning)
            for path, blob in items:
                z.writestr(path, blob)
        return stream.getvalue()

    def meta(**kwargs):
        return pack([(k, canonical(package.manifest | kwargs) if k == "manifest.json" else v) for k, v in source])

    reject(b"not an archive", "invalid_archive")
    reject(raw + b"edit", "archive_mismatch", sha=digest(raw))
    reject(raw, "organization_mismatch", org="different")
    reject(meta(schema_version=2), "unsupported_format")
    reject(meta(published=not package.manifest["published"]), "metadata_mismatch")
    reject(meta(content_sha256="0" * 64), "index_mismatch")
    reject(pack([*source, ("../escape", b"file")]), "invalid_entry")
    reject(pack([*source, source[-1]]), "invalid_entry")
    reject(pack([(source[0][0], b"changed"), *source[1:]]), "asset_mismatch")
    reject(pack(source, ZIP_DEFLATED), "invalid_entry")
    reject(pack(source[1:]), "index_mismatch")
    for attr in ("MAX_TOTAL_BYTES", "MAX_JSON_BYTES", "MAX_FILE_BYTES", "MAX_FILES"):
        with monkeypatch.context() as patch:
            patch.setattr(check, attr, 1)
            reject(raw, "package_limit")


async def test_preflight_rejects_broken_dependencies_and_accepts_hosted_documents(db, org, teaching_course):
    from copy import deepcopy

    import pytest
    from src.services.courses.transfer.package_check import check_package
    from src.services.courses.transfer.package_format import PackageError, build_package, digest
    from src.tests.services.test_package_export import EXPORT_OPTIONS

    raw = await _source_archive(db, org, teaching_course[0])
    package = check_package(raw, expected_sha256=digest(raw), org_uuid=org.org_uuid)

    def check(course, assets=package.assets):
        data = build_package(course, assets, org_uuid=org.org_uuid, **EXPORT_OPTIONS)
        return check_package(data, expected_sha256=digest(data), org_uuid=org.org_uuid)

    for change in ("link", "missing", "extra", "test", "activity", "asset", "private", "unknown", "assignment"):
        document = deepcopy(package.course)
        assets = dict(package.assets)
        acts = document["chapters"][0]["activities"]
        task = acts[2]["assignment"]["tasks"][0]
        if change == "link":
            document["required_assignment_uuids"] = ["missing"]
        elif change == "missing":
            assets.popitem()
        elif change == "extra":
            assets[digest(b"extra")] = b"extra"
        elif change == "test":
            task["contents"]["test_cases"].clear()
        elif change == "activity":
            acts[1]["activity_uuid"] = acts[0]["activity_uuid"]
        elif change == "asset":
            task["contents"]["explanation"] = '![file](https://example.invalid/file)'
        elif change == "private":
            acts[0]["details"]["api_key"] = "never-import"
        elif change == "unknown":
            task["contents"]["unknown"] = "unrecognized"
        else:
            acts[2]["assignment"] = None
        with pytest.raises(PackageError):
            check(document, assets)
    document = deepcopy(package.course)
    document["chapters"][0]["activities"].append({
        **document["chapters"][0]["activities"][0],
        "activity_uuid": "activity_new", "activity_type": "TYPE_DOCUMENT",
        "activity_sub_type": "SUBTYPE_DOCUMENT_PDF", "blocks": [],
        "content": {"filename": document["thumbnail_image"]},
    })
    assert check(document).summary["counts"]["activities"] == 9


class _ReceiptBook:
    def __init__(self):
        self.receipts = {}

    async def lookup(self, key):
        return self.receipts.get(key)

    async def record(self, key, signature, result):
        self.receipts[key] = (signature, result)


async def test_restore_records_one_result_per_request(db, org, admin_user, teaching_course, monkeypatch):
    import pytest
    from sqlalchemy import select
    from src.db.courses.courses import Course
    from src.services.courses.transfer import package_check, package_verify
    from src.services.courses.transfer.package_format import PackageError, digest

    source = teaching_course[5]
    source.drip_settings = {}
    await db.flush()
    raw = await _source_archive(db, org, source)
    package = package_check.check_package(raw, expected_sha256=digest(raw), org_uuid=org.org_uuid)
    org_id, user_id = org.id, admin_user.id
    ledger = _ReceiptBook()
    await db.commit()

    async def restore(key, signature="bound", organization=org_id):
        return await package_verify.restore_package(
            db, package, org_id=organization, user_id=user_id, name="Reused", operation_id=key,
            arguments_sha256=signature, ledger=ledger,
        )

    first = await restore("one")
    assert await restore("one") == first
    with pytest.raises(PackageError, match="operation_conflict"):
        await restore("one", "changed")
    with pytest.raises(PackageError, match="organization_mismatch"):
        await restore("two", organization=org_id + 900)
    with pytest.raises(PackageError, match="invalid_operation"):
        await restore("")
    second = await restore("two")
    assert second != first
    before = set((await db.execute(select(Course.course_uuid))).scalars())
    assert {first, second, package.course["course_uuid"]} <= before
    original = package_verify.verify_draft

    def tamper(source, draft, ids, name):
        draft.course["chapters"][0]["activities"][0]["name"] = "changed during restore"
        original(source, draft, ids, name)

    monkeypatch.setattr(package_verify, "verify_draft", tamper)
    with pytest.raises(PackageError, match="draft_mismatch"):
        await restore("three")
    assert "three" not in ledger.receipts
    assert before == set((await db.execute(select(Course.course_uuid))).scalars())


async def test_verify_preserves_content_but_rejects_publication_and_dates(db, org, teaching_course):
    from copy import deepcopy
    import pytest
    from src.services.courses.transfer import package_check, package_verify
    from src.services.courses.transfer.package_format import PackageError, digest

    raw = await _source_archive(db, org, teaching_course[0])
    package = package_check.check_package(raw, expected_sha256=digest(raw), org_uuid=org.org_uuid)
    course = package.course
    course["chapters"][0]["drip_rule"]["mode"] = "date"
    course["chapters"][0]["activities"][2]["assignment"]["ungraded"] = True
    draft = deepcopy(package)
    target = draft.course
    target.update(course_uuid="course_other", name="New", published=False, public=False)
    mapping = {course["course_uuid"]: "course_other"}
    package_verify._without_schedule(target)
    target["chapters"][0]["drip_rule"]["release_at"] = "stale"
    with pytest.raises(PackageError, match="drip_rule"):
        package_verify.verify_draft(package, draft, mapping, "New")
    target["drip_settings"]["notify_email"] = True
    with pytest.raises(PackageError, match="drip_settings"):
        package_verify.verify_draft(package, draft, mapping, "New")
    target["published"] = True
    with pytest.raises(PackageError, match="draft_mismatch"):
        package_verify.verify_draft(package, draft, mapping, "New")


async def test_restore_checks_saved_bytes_and_rolls_back_a_failed_receipt(
    db, org, admin_user, teaching_course, monkeypatch, tmp_path,
):
    from pathlib import Path

    import pytest
    from sqlalchemy import select
    from src.db.courses.courses import Course
    from src.services.courses.transfer import package_assets, package_check, package_verify, storage_utils
    from src.services.courses.transfer.package_format import digest

    raw = await _source_archive(db, org, teaching_course[0])
    package = package_check.check_package(raw, expected_sha256=digest(raw), org_uuid=org.org_uuid)
    await db.commit()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(storage_utils, "is_s3_enabled", lambda: False)
    monkeypatch.setattr(package_assets, "_read_file", lambda key: Path(key).read_bytes())

    class Interrupt(_ReceiptBook):
        async def record(self, key, signature, result):
            assert any(path.is_file() for path in tmp_path.rglob("*"))
            raise OSError("receipt failed")

    args = dict(org_id=org.id, user_id=admin_user.id, name="New", operation_id="copy",
                arguments_sha256="copy-signature")
    before = set((await db.execute(select(Course.course_uuid))).scalars())
    with pytest.raises(OSError, match="receipt failed"):
        await package_verify.restore_package(db, package, ledger=Interrupt(), **args)
    assert before == set((await db.execute(select(Course.course_uuid))).scalars())
    assert not any(path.is_file() for path in tmp_path.rglob("*"))
    restored = await package_verify.restore_package(db, package, ledger=_ReceiptBook(), **args)
    assert restored not in before
    assert set(package.assets.values()) == {p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


async def test_interruption_after_required_policy_and_source_reimport(
    db, org, admin_user, teaching_course, monkeypatch, tmp_path,
):
    from pathlib import Path

    import pytest
    from sqlalchemy import select
    from src.db.courses.activities import Activity
    from src.db.courses.courses import Course
    from src.services.courses.imagepit_completion import assignment_states
    from src.services.courses.transfer import package_assets, package_check, package_restore, package_verify, storage_utils
    from src.services.courses.transfer.package_format import digest

    raw = await _source_archive(db, org, teaching_course[0])
    source_id = teaching_course[0].id
    original_lesson = teaching_course[2].activity_uuid
    package = package_check.check_package(raw, expected_sha256=digest(raw), org_uuid=org.org_uuid)
    args = dict(org_id=org.id, user_id=admin_user.id, name="Independent", operation_id="first",
                arguments_sha256="verified", ledger=_ReceiptBook())
    await db.commit()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(storage_utils, "is_s3_enabled", lambda: False)
    monkeypatch.setattr(package_assets, "_read_file", lambda key: Path(key).read_bytes())
    original = package_restore.stage_policy

    async def stop_after_policy(session, course, required):
        policy = await original(session, course, required)
        assert policy.required_assignment_uuids and not policy.locked
        raise RuntimeError("interrupt after policy")

    with monkeypatch.context() as patch:
        patch.setattr(package_restore, "stage_policy", stop_after_policy)
        with pytest.raises(RuntimeError, match="interrupt after policy"):
            await package_verify.restore_package(db, package, **args)
    assert not (await db.execute(select(Course).where(Course.name == "Independent"))).first()
    new = await package_verify.restore_package(db, package, **args)
    dest = (await db.execute(select(Course).where(Course.course_uuid == new))).scalar_one()
    states = await assignment_states(db, [dest.id], args["user_id"])
    assert len(states) == 6 and all(attempt is None for _, attempt, _ in states)
    # Simulate the importer finding its source binding after reconnecting.
    lessons = (await db.execute(select(Activity).where(Activity.course_id.in_([source_id, dest.id])))).scalars().all()
    bound = [a for a in lessons if (a.extra_metadata or {}).get("outline", {}).get("documentId")
             == "synthetic-outline-origin"]
    assert [a.activity_uuid for a in bound] == [original_lesson]
    bound[0].content = {"type": "doc", "content": []}
    await db.commit()
    reread = await _source_archive(db, org, dest)
    assert package.assets.keys() == package_check.check_package(
        reread, expected_sha256=digest(reread), org_uuid=package.manifest["org_uuid"]
    ).assets.keys()


async def test_translated_links_outline_images_and_sqlite_survive_roundtrip(
    db, org, admin_user, teaching_course, draft_storage, monkeypatch,
):
    from src.services.courses.transfer import package_verify
    from src.tests.services.test_package_export import ATTACHMENTS
    source, chapter, lesson, linked, task, _, files = teaching_course
    source.slug = "typescript"
    source.description = "Read https://example.org/course/typescript/?x=1"
    lesson.extra_metadata = {**lesson.extra_metadata, "reader_layout": "sections"}
    sql = f"orgs/{org.org_uuid}/courses/{source.course_uuid}/activities/{lesson.activity_uuid}/dynamic/blocks/codePlayground/b/demo.db"
    files["content/" + sql] = b"SQLite format 3\0" + bytes(100)
    image = f"/api/v1/courses/{source.course_uuid}/activities/{lesson.activity_uuid}/outline-images/{ATTACHMENTS[0]}"
    code = {"type": "blockCode", "attrs": {"sqliteDbPath": sql}}
    step = {"type": "blockRichMarkdown", "attrs": {"source": f"![step]({image})"}}
    lesson.content = _doc(*lesson.content["content"], code, step)
    target = f"https://example.org/course/{source.course_uuid}/activity/{lesson.activity_uuid}"
    for act in (linked, lesson):
        translated = (await db.execute(select(ActivityTranslation).where(
            ActivityTranslation.activity_id == act.id))).scalar_one()
        if act == linked:
            linked.content = _doc(_paragraph(f"See {target} here"))
            from src.services.courses.translations.content import apply_segments, current_translations
            segments = current_translations(linked.content, _doc(_paragraph(f"Voir {target} ici")))
            translated.content, _ = apply_segments(linked.content, segments)
        else:
            translated.content = _doc(*translated.content["content"], code, step)
    # Same image bytes, two different Outline IDs. The draft can use segments.
    monkeypatch.setattr(package_assets, "read_outline_image", lambda *args, **kwargs: LESSON_CONTENT)
    later = await _insert(db, Chapter, course_id=source.id, org_id=org.id, chapter_uuid=_uuid("chapter", 29),
                          name="Prerequisite", **STAMP)
    await _insert(db, CourseChapter, chapter_id=later.id, course_id=source.id, org_id=org.id, order=8, **STAMP)
    chapter.drip_rule = {"mode": "delay", "delay_days": 2, "require_chapters": [later.chapter_uuid]}
    await db.commit()
    package = await _package(db, org, source)
    assert "segments" in package.course["translations"]["activities"][linked.activity_uuid]["en"]
    assert "content" in package.course["translations"]["activities"][lesson.activity_uuid]["en"]
    monkeypatch.setattr(package_assets, "_read_file", lambda key: Path(key).read_bytes())
    new = await package_verify.restore_package(
        db, package, org_id=org.id, user_id=admin_user.id, name="Copy", operation_id="test",
        arguments_sha256="verified", ledger=_ReceiptBook())
    draft = (await db.execute(select(Course).where(Course.course_uuid == new))).scalar_one()
    assert draft.description == "Read https://example.org/course/typescript/?x=1"
    rows = (await db.execute(select(Activity).where(Activity.course_id == draft.id))).scalars().all()
    restored = next(a for a in rows if (a.extra_metadata or {}).get("reader_layout"))
    assert restored.extra_metadata == {"reader_layout": "sections", "executable_examples": True}
    path = restored.content["content"][-2]["attrs"]["sqliteDbPath"]
    assert new in path and Path("content", path).read_bytes() == files["content/" + sql]
    assert f"/courses/{new}/" in restored.content["content"][-1]["attrs"]["source"]



async def test_task_diagrams_survive_roundtrip(db, org, admin_user, teaching_course, draft_storage, monkeypatch):
    from src.routers.local_content import _local_media_type
    from src.services.courses.transfer import package_verify
    source, _, lesson, _, task, _, files = teaching_course
    # The diagram belongs to the lesson and is shown in the following assignment.
    name = "diagram_" + "a" * 32 + ".svg"
    base = f"content/orgs/{org.org_uuid}/courses/{source.course_uuid}/activities"
    path = f"{base}/{lesson.activity_uuid}/dynamic/blocks/imageBlock/{_uuid('block', 71)}/{name}"
    files[path] = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    figure = f"Goal\n\n![goal](/{path})"
    assignment = await db.get(Assignment, task.assignment_id)
    assignment.description = assignment.solution = task.description = figure
    translated = (await db.execute(select(ActivityTranslation).where(
        ActivityTranslation.activity_id == task.activity_id))).scalar_one()
    translated.extra = {"assignment": {"description": figure},
                        "tasks": {task.assignment_task_uuid: {"description": figure}}}
    await db.commit()

    package = await _package(db, org, source)
    packed = f"Goal\n\n![goal](package://assets/{digest(files[path])}/{name})"
    entry = next(a["assignment"] for ch in package.course["chapters"] for a in ch["activities"]
                 if a["assignment"] and a["assignment"]["assignment_uuid"] == assignment.assignment_uuid)
    assert (entry["description"], entry["solution"], entry["tasks"][0]["description"]) == (packed,) * 3

    monkeypatch.setattr(package_assets, "_read_file", lambda key: Path(key).read_bytes())
    new = await package_verify.restore_package(
        db, package, org_id=org.id, user_id=admin_user.id, name="Copy", operation_id="test",
        arguments_sha256="verified", ledger=_ReceiptBook())
    draft = (await db.execute(select(Course).where(Course.course_uuid == new))).scalar_one()
    restored = (await db.execute(select(Assignment, Activity).join(
        Activity, Activity.id == Assignment.activity_id).where(
        Assignment.course_id == draft.id, Assignment.title == assignment.title))).one()
    url = package_assets.markdown_images(restored.Assignment.description)
    url = next(url).removeprefix("/")
    assert f"/courses/{new}/activities/{restored.Activity.activity_uuid}/" in url
    assert Path(url).read_bytes() == files[path]
    assert _local_media_type(url.removeprefix("content/")) == "image/svg+xml"
    saved_task = (await db.execute(select(AssignmentTask).where(
        AssignmentTask.assignment_id == restored.Assignment.id, AssignmentTask.order == 0))).scalar_one()
    saved_extra = (await db.execute(select(ActivityTranslation.extra).where(
        ActivityTranslation.activity_id == restored.Activity.id))).scalar_one()
    assert {restored.Assignment.description, restored.Assignment.solution, saved_task.description,
            saved_extra["assignment"]["description"], saved_extra["tasks"][saved_task.assignment_task_uuid]["description"],
            } == {f"Goal\n\n![goal](/{url})"}


@pytest.mark.parametrize("place", ["other-course", "other-activity", "other-name", "external"])
async def test_task_diagrams_outside_the_course_are_refused(db, org, teaching_course, place):
    source, _, lesson, _, task, _, files = teaching_course
    course = _uuid("course", 99) if place == "other-course" else source.course_uuid
    activity = _uuid("activity", 99) if place == "other-activity" else lesson.activity_uuid
    name = "private.svg" if place == "other-name" else "diagram_" + "a" * 32 + ".svg"
    path = f"content/orgs/{org.org_uuid}/courses/{course}/activities/{activity}/dynamic/blocks/imageBlock/{_uuid('block', 71)}/{name}"
    files[path] = b"<svg/>"
    assignment = await db.get(Assignment, task.assignment_id)
    assignment.description = f"![goal]({'https://example.org' if place == 'external' else ''}/{path})"
    await db.commit()
    with pytest.raises(PackageError) as error:
        await _package(db, org, source)
    assert error.value.code == "external_asset"


async def test_step_images_survive_roundtrip(db, org, admin_user, teaching_course, draft_storage, monkeypatch):
    from src.services.courses.transfer import package_verify
    source, _, lesson, _, _, _, files = teaching_course
    base = (f"content/orgs/{org.org_uuid}/courses/{source.course_uuid}/activities/{lesson.activity_uuid}"
            "/dynamic/blocks/imageBlock")
    shown = [f"{base}/{_uuid('block', number)}/{name}" for number, name in
             ((81, "screen.png"), (82, "photo.jpeg"), (83, "move.gif"), (84, "small.webp"))]
    files.update({path: path.encode() for path in shown})
    steps = {"type": "blockRichMarkdown", "attrs": {
        "source": ":::steps\n" + "\n".join(f"1. Open\n\n   ![step](/{path})\n" for path in shown) + ":::"}}
    lesson.content = _doc(*lesson.content["content"], steps)
    translated = (await db.execute(select(ActivityTranslation).where(
        ActivityTranslation.activity_id == lesson.id))).scalar_one()
    translated.content = _doc(*translated.content["content"], steps)
    await db.commit()

    package = await _package(db, org, source)
    assert {digest(files[path]) for path in shown} <= package.assets.keys()

    monkeypatch.setattr(package_assets, "_read_file", lambda key: Path(key).read_bytes())
    new = await package_verify.restore_package(
        db, package, org_id=org.id, user_id=admin_user.id, name="Copy", operation_id="test",
        arguments_sha256="verified", ledger=_ReceiptBook())
    draft = (await db.execute(select(Course).where(Course.course_uuid == new))).scalar_one()
    restored = (await db.execute(select(Activity).where(
        Activity.course_id == draft.id, Activity.name == lesson.name))).scalar_one()
    saved = (await db.execute(select(ActivityTranslation.content).where(
        ActivityTranslation.activity_id == restored.id))).scalar_one()
    for content in (restored.content, saved):
        urls = list(package_assets.markdown_images(content["content"][-1]["attrs"]["source"]))
        assert [Path(url[1:]).read_bytes() for url in urls] == [files[path] for path in shown]
        assert [Path(url).suffix for url in urls] == [".png", ".jpg", ".gif", ".webp"]
        assert all(f"/courses/{new}/activities/{restored.activity_uuid}/" in url for url in urls)
    # The draft can be packaged again.
    again = await _package(db, org, draft)
    assert again.assets.keys() == package.assets.keys()


@pytest.mark.parametrize("place", ["other-course", "other-activity", "other-format", "nested", "external"])
async def test_step_images_outside_the_lesson_are_refused(db, org, teaching_course, place):
    source, _, lesson, _, _, _, files = teaching_course
    course = _uuid("course", 99) if place == "other-course" else source.course_uuid
    activity = _uuid("activity", 99) if place == "other-activity" else lesson.activity_uuid
    name = {"other-format": "private.svg", "nested": "folder/screen.png"}.get(place, "screen.png")
    path = f"content/orgs/{org.org_uuid}/courses/{course}/activities/{activity}/dynamic/blocks/imageBlock/{_uuid('block', 81)}/{name}"
    files[path] = b"screen"
    lesson.content = _doc({"type": "blockRichMarkdown", "attrs": {
        "source": f"![step]({'https://example.org' if place == 'external' else ''}/{path})"}})
    await db.commit()
    with pytest.raises(PackageError) as error:
        await _package(db, org, source)
    assert error.value.code == ("invalid_asset" if place in ("other-format", "nested") else "external_asset")


async def test_task_images_survive_roundtrip(db, org, admin_user, teaching_course, draft_storage, monkeypatch):
    from src.services.courses.transfer import package_verify
    source, _, lesson, _, task, _, files = teaching_course
    # The images belong to the lesson and are shown in the following assignment.
    base = (f"content/orgs/{org.org_uuid}/courses/{source.course_uuid}/activities/{lesson.activity_uuid}"
            "/dynamic/blocks/imageBlock")
    shown = [f"{base}/{_uuid('block', number)}/{name}" for number, name in
             ((91, "screen.png"), (92, "photo.jpeg"), (93, "move.gif"), (94, "small.webp"))]
    files.update({path: path.encode() for path in shown})
    text = "\n\n".join(f"![goal](/{path})" for path in shown)
    assignment = await db.get(Assignment, task.assignment_id)
    assignment.description = assignment.solution = task.description = text
    translated = (await db.execute(select(ActivityTranslation).where(
        ActivityTranslation.activity_id == task.activity_id))).scalar_one()
    translated.extra = {"assignment": {"description": text},
                        "tasks": {task.assignment_task_uuid: {"description": text}}}
    await db.commit()

    package = await _package(db, org, source)
    assert {digest(files[path]) for path in shown} <= package.assets.keys()

    monkeypatch.setattr(package_assets, "_read_file", lambda key: Path(key).read_bytes())
    new = await package_verify.restore_package(
        db, package, org_id=org.id, user_id=admin_user.id, name="Copy", operation_id="test",
        arguments_sha256="verified", ledger=_ReceiptBook())
    draft = (await db.execute(select(Course).where(Course.course_uuid == new))).scalar_one()
    restored = (await db.execute(select(Assignment, Activity).join(
        Activity, Activity.id == Assignment.activity_id).where(
        Assignment.course_id == draft.id, Assignment.title == assignment.title))).one()
    saved_task = (await db.execute(select(AssignmentTask).where(
        AssignmentTask.assignment_id == restored.Assignment.id, AssignmentTask.order == 0))).scalar_one()
    extra = (await db.execute(select(ActivityTranslation.extra).where(
        ActivityTranslation.activity_id == restored.Activity.id))).scalar_one()
    for saved in (restored.Assignment.description, restored.Assignment.solution, saved_task.description,
                  extra["assignment"]["description"], extra["tasks"][saved_task.assignment_task_uuid]["description"]):
        urls = list(package_assets.markdown_images(saved))
        assert [Path(url[1:]).read_bytes() for url in urls] == [files[path] for path in shown]
        assert [Path(url).suffix for url in urls] == [".png", ".jpg", ".gif", ".webp"]
        assert all(f"/courses/{new}/activities/{restored.Activity.activity_uuid}/" in url for url in urls)
    # The draft can be packaged again.
    again = await _package(db, org, draft)
    assert again.assets.keys() == package.assets.keys()


@pytest.mark.parametrize("place", ["other-course", "other-activity", "other-format", "nested", "external"])
async def test_task_images_outside_the_course_are_refused(db, org, teaching_course, place):
    source, _, lesson, _, task, _, files = teaching_course
    course = _uuid("course", 99) if place == "other-course" else source.course_uuid
    activity = _uuid("activity", 99) if place == "other-activity" else lesson.activity_uuid
    name = {"other-format": "screen.bmp", "nested": "folder/screen.png"}.get(place, "screen.png")
    path = f"content/orgs/{org.org_uuid}/courses/{course}/activities/{activity}/dynamic/blocks/imageBlock/{_uuid('block', 91)}/{name}"
    files[path] = b"screen"
    assignment = await db.get(Assignment, task.assignment_id)
    assignment.description = f"![goal]({'https://example.org' if place == 'external' else ''}/{path})"
    await db.commit()
    with pytest.raises(PackageError) as error:
        await _package(db, org, source)
    assert error.value.code == "external_asset"


async def test_code_blank_ids_are_scoped_to_task_and_kind(db, org, teaching_course):
    package = await _package(db, org, teaching_course[0])
    task = package.course["chapters"][0]["activities"][2]["assignment"]["tasks"][0]
    first, other = deepcopy(task), deepcopy(task)
    first["contents"]["test_cases"][0]["id"] = "value"
    other["assignment_task_uuid"] = _uuid("task", 9999)
    ids = {}
    for row in (first, other):
        package_restore._task_contents(row, ids)
    blank = other["contents"]["blanks"][0]["id"]
    assert blank not in (first["contents"]["blanks"][0]["id"], first["contents"]["test_cases"][0]["id"])
    assert len(blank) <= 32 and "-" not in blank
