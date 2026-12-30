"""Integration coverage for the private teaching package and its DB snapshot."""

import io
import json
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile

import pytest
from sqlalchemy import delete, text, update

from src.db.courses.activities import Activity, ActivitySubTypeEnum, ActivityTypeEnum
from src.db.courses.assignments import Assignment, AssignmentTask, AssignmentTaskSubmission, AssignmentUserSubmission
from src.db.courses.blocks import Block, BlockTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CourseCompletionRule
from src.db.courses.peer_reviews import AssignmentPeerReviewSettings
from src.db.courses.translations import ActivityTranslation, ChapterTranslation, CourseTranslation
from src.services.courses.transfer import export_service, package_assets
from src.services.courses.transfer.package_export import collect_course, export_package
from src.services.courses.transfer.package_format import PackageError, digest


EXPORT_OPTIONS = {"version": "1.0", "revision": "test-revision", "exported_at": "2026-01-02T03:04:05Z"}
STAMP = {"creation_date": "2026-01-02", "update_date": "2026-01-02"}
ATTACHMENTS = (str(UUID(int=100)), str(UUID(int=101)))
LESSON_CONTENT = b"synthetic source image"
TRANSLATED_CONTENT = b"synthetic translation image"


def _uuid(kind, serial):
    return f"{kind}_{UUID(int=serial)}"


def _doc(*nodes):
    return {"type": "doc", "content": list(nodes)}


def _paragraph(value, marks=None):
    node = {"type": "text", "text": value}
    if marks:
        node["marks"] = marks
    return {"type": "paragraph", "content": [node]}


def _image(attachment):
    return {"type": "blockImage", "attrs": {"outlineAttachmentId": attachment}}


def _metadata():
    return {
        "outline": {
            "documentId": "synthetic-outline-origin",
            "images": {
                ident: {"objectKey": f"uploads/{UUID(int=99)}/{ident}/image.png", "contentType": "image/png"}
                for ident in ATTACHMENTS
            },
        }
    }


async def _insert(db, model, **fields):
    row = model(**fields)
    db.add(row)
    await db.flush()
    return row


async def _chapter(db, org, serial, name, **course_fields):
    course = await _insert(
        db, Course, org_id=org.id, course_uuid=_uuid("course", serial), name=name,
        public=False, published=True, open_to_contributors=False, default_locale="ja", **course_fields,
    )
    chapter = await _insert(
        db, Chapter, course_id=course.id, org_id=org.id, chapter_uuid=_uuid("chapter", serial),
        name="Exercises",
    )
    await _insert(
        db, CourseChapter, chapter_id=chapter.id, course_id=course.id,
        org_id=org.id, order=1, **STAMP,
    )
    return course, chapter


async def _activity(db, chapter, serial, order, *, content=None, extra_metadata=None, kind="DYNAMIC"):
    subtypes = {"DYNAMIC": "DYNAMIC_PAGE", "ASSIGNMENT": "ASSIGNMENT_ANY"}
    activity = await _insert(
        db, Activity, org_id=chapter.org_id, course_id=chapter.course_id,
        activity_uuid=_uuid("activity", serial), name=f"Lesson {order}",
        activity_type=ActivityTypeEnum(f"TYPE_{kind}"), activity_sub_type=ActivitySubTypeEnum(f"SUBTYPE_{subtypes[kind]}"),
        content=content or {}, extra_metadata=extra_metadata, published=order != 1,
        details={"subtitle": "Teaching notes", "execution_token": "excluded-token"},
        **STAMP,
    )
    await _insert(
        db, ChapterActivity, activity_id=activity.id, chapter_id=chapter.id,
        course_id=chapter.course_id, org_id=chapter.org_id, order=order, **STAMP,
    )
    return activity


def _contents(kind):
    quiz = {
        "questionText": "Pick a planet", "questionUUID": "quiz-question", "response_type": "single",
        "options": [{"optionUUID": "quiz-option", "text": "Mars", "assigned_right_answer": True}],
    }
    form = {
        "questionText": "A color: ___", "questionUUID": "form-question",
        "blanks": [{"blankUUID": "form-blank", "placeholder": "Color", "correctAnswer": "red"}],
    }
    return {
        "QUIZ": {"questions": [quiz], "grading_mode": "partial_credit", "submissions": ["excluded-record"]},
        "FORM": {"questions": [form]},
        "CODE": {
            "format": "code_blanks", "template": "{{value}}", "language_id": 101,
            "blanks": [{"id": "value", "mode": "exact", "answer": "42"}],
            "starter_code": "const value = 0", "solution_code": "const value = 42",
            "explanation": "A constant expression is sufficient",
            "grading_mode": "custom_weights", "version": "excluded-version", "version_salt": "excluded-salt",
            "grading_seed": "excluded-seed", "allow_student_run": True,
            "test_cases": [
                {"id": f"check-{i}", "stdin": str(i), "expectedStdout": "42", "hidden": i > 1, "weight": i + 1}
                for i in range(4)
            ],
        },
        "NUMBER_ANSWER": {"prompt": "Distance", "correct_value": 8.5, "tolerance": 0.25, "unit": "m"},
        "SHORT_ANSWER": {
            "prompt": "Explain your work", "correct_answers": ["synthetic answer"],
            "match_mode": "contains", "explanation": "Synthetic worked explanation", "imagepit_multiline": True,
        },
        "FILE_SUBMISSION": {"instructions": "Upload your work"},
    }[kind]


@pytest.fixture
async def teaching_course(db, org, regular_user, monkeypatch):
    course, chapter = await _chapter(
        db, org, 1, "First training day", thumbnail_image="cover.png",
        drip_settings={"enabled": True, "anchor": "enrollment", "early_access_usergroups": ["excluded-group"]},
        seo={"title": "Exercises", "client_secret": "excluded-course-secret"},
        extra_metadata={"external_auth": "excluded-org-auth"},
    )
    parent = {"chapter_id": chapter.id, "course_id": course.id, "org_id": org.id}
    chapter.drip_rule = {"mode": "delay", "delay_days": 2, "require_chapters": []}
    lesson = await _activity(
        db, chapter, 10, 1, extra_metadata=_metadata(),
        content=_doc(
            _paragraph("Start here", [{"type": "comment", "attrs": {"threadId": "excluded-comment"}}]),
            _image(ATTACHMENTS[0]),
        ),
    )
    href = f"/course/{course.course_uuid}/activity/{lesson.activity_uuid}"
    linked = await _activity(
        db, chapter, 11, 0,
        content=_doc(_paragraph("Return to lesson", [{"type": "link", "attrs": {"href": href}}])),
    )
    block = await _insert(
        db, Block, block_uuid=_uuid("block", 12), block_type=BlockTypeEnum.BLOCK_IMAGE, activity_id=linked.id,
        content={"file_id": "figure", "file_format": "png", "activity_uuid": linked.activity_uuid},
        **parent, **STAMP,
    )
    linked.content = _doc(
        *linked.content["content"],
        {"type": "blockImage", "attrs": {"blockObject": {"block_uuid": block.block_uuid, "id": block.id}}},
    )
    reference_tasks = []
    first_assignment = None
    first_task = None
    for order, task_kinds in enumerate([
        ("CODE", "QUIZ", "FORM"), ("NUMBER_ANSWER", "SHORT_ANSWER"), ("FILE_SUBMISSION",),
        ("QUIZ", "FORM"), ("SHORT_ANSWER", "NUMBER_ANSWER"), ("FILE_SUBMISSION",),
    ], start=2):
        activity = await _activity(db, chapter, order + 20, order, kind="ASSIGNMENT")
        assignment = await _insert(
            db, Assignment, activity_id=activity.id, assignment_uuid=_uuid("assignment", order),
            title=f"Assessment {order}", description="Synthetic assessment", grading_type="PERCENTAGE",
            auto_grading=True, published=True, show_correct_answers=True, allow_retries=True,
            max_retries=3, pass_threshold_percentage=70, solution="Worked answer", solution_format="markdown",
            solution_reveal="AFTER_GRADING", solution_file="answer.pdf" if order == 2 else None,
            ai_grading_mode="SUGGEST", ai_grading_instructions="Explain each scoring decision",
            **parent, **STAMP,
        )
        for index, kind in enumerate(task_kinds):
            task = await _insert(
                db, AssignmentTask, assignment_id=assignment.id, activity_id=activity.id,
                assignment_task_uuid=_uuid("task", order * 10 + index), assignment_type=kind,
                title=f"{kind} task", description="Read the instructions", hint="Try a small example",
                contents=_contents(kind), max_grade_value=80,
                order=index if index != 2 else None, reference_file="practice.zip" if kind == "FILE_SUBMISSION" else None,
                **parent, **STAMP,
            )
            if kind == "FILE_SUBMISSION":
                reference_tasks.append((activity, assignment, task))
            if (order, index) == (2, 0):
                first_assignment, first_task = assignment, task
                assignment.ai_grading_task_instructions = {task.assignment_task_uuid: "Check behavior"}

    await _insert(
        db, CourseCompletionRule, course_id=course.id,
        required_assignment_uuids=[first_assignment.assignment_uuid],
    )
    await _insert(
        db, AssignmentPeerReviewSettings, assignment_id=first_assignment.id, org_id=org.id,
        enabled=True, prompts=[{"key": "note", "label": "A suggestion", "min_chars": 10}],
        rubric=[{"id": "criterion", "title": "Correctness", "levels": [
            {"id": "pass", "points": 2, "label": "Correct"}, {"id": "fail", "points": 0, "label": "Revise"},
        ]}],
        calibration_samples=[{
            "id": "example", "title": "Practice", "content": "Teacher-authored example",
            "scores": {"criterion": "pass"}, "explanation": "The result matches",
            "user_id": 893, "submission": "excluded-peer-submission",
        }],
        **STAMP,
    )
    await _insert(
        db, AssignmentUserSubmission, assignment_id=first_assignment.id, user_id=regular_user.id,
        assignmentusersubmission_uuid="excluded-submission", grade=91, overall_feedback="excluded-feedback",
        **STAMP,
    )
    await _insert(
        db, AssignmentTaskSubmission, assignment_task_id=first_task.id, activity_id=first_task.activity_id,
        course_id=course.id, chapter_id=chapter.id, user_id=regular_user.id, assignment_type="CODE",
        assignment_task_submission_uuid="excluded-task-attempt", task_submission_grade_feedback="excluded-grade",
        task_submission={"code": "excluded-learner-code"}, **STAMP,
    )
    await _insert(
        db, CourseTranslation, org_id=org.id, course_id=course.id,
        locale="en", name="Translated course", status="published",
    )
    await _insert(
        db, ChapterTranslation, **parent, locale="en", name="Translated chapter", status="published",
    )
    for activity_id, kwargs in (
        (lesson.id, {"content": _doc(_paragraph("Translated lesson"), _image(ATTACHMENTS[1]))}),
        (linked.id, {"content": _doc(
            _paragraph("Translated link", [{"type": "link", "attrs": {"href": href}}]),
            linked.content["content"][1],
        )}),
        (first_task.activity_id, {"extra": {
            "assignment": {"description": "Translated instructions"},
            "tasks": {first_task.assignment_task_uuid: {
                "title": "Translated task", "contents": {"explanation": "Translated explanation",
                                                         "test_cases.0.stdin": "excluded-test-replacement"},
            }},
        }}),
    ):
        await _insert(
            db, ActivityTranslation, org_id=org.id, course_id=course.id, activity_id=activity_id,
            locale="en", name="Translated activity", status="published", **kwargs,
        )

    other, other_chapter = await _chapter(db, org, 2, "Second training day")
    other_lesson = await _activity(db, other_chapter, 13, 0, content=_doc(_paragraph("Standalone page")))
    await _insert(db, CourseTranslation, org_id=org.id, course_id=other.id, locale="en", name="Other day")
    await _insert(
        db, ActivityTranslation, org_id=org.id, course_id=other.id, activity_id=other_lesson.id,
        locale="en", content=_doc(_paragraph("Translated standalone page")),
    )
    base = f"content/orgs/{org.org_uuid}/courses/{course.course_uuid}"
    native = f"{base}/activities/{linked.activity_uuid}/dynamic/blocks/imageBlock/{block.block_uuid}/figure.png"
    solution_activity = _uuid("activity", 22)
    solution = f"{base}/activities/{solution_activity}/assignments/{first_assignment.assignment_uuid}/solution/answer.pdf"
    local_files = {f"{base}/thumbnails/cover.png": LESSON_CONTENT, native: b"native image", solution: b"answer PDF"}
    for number, (activity, assignment, task) in enumerate(reference_tasks):
        path = f"{base}/activities/{activity.activity_uuid}/assignments/{assignment.assignment_uuid}"
        local_files[f"{path}/tasks/{task.assignment_task_uuid}/practice.zip"] = f"exercise ZIP {number}".encode()
    monkeypatch.setattr(package_assets, "_read_file", local_files.__getitem__)
    monkeypatch.setattr(
        package_assets, "read_outline_image",
        lambda metadata, attachment, *, maximum: dict(zip(ATTACHMENTS, (LESSON_CONTENT, TRANSLATED_CONTENT)))[attachment],
    )
    return course, chapter, lesson, linked, first_task, other, local_files


def _unzip(data):
    with ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        course = json.loads(archive.read("course.json"))
        for path, record in manifest["files"].items():
            payload = archive.read(path)
            assert record == {"bytes": len(payload), "sha256": digest(payload)}
        assert set(archive.namelist()) == {"manifest.json", *manifest["files"]}
        assets = {name.removeprefix("assets/"): archive.read(name) for name in archive.namelist() if name.startswith("assets/")}
    return manifest, course, assets


def _blob(reference, assets):
    digest_value, name = package_assets.parse_reference(reference)
    return assets[digest_value], name


async def test_package_round_trip_teaching_definition(db, org, teaching_course):
    source, chapter, lesson, _, source_task, other, _ = teaching_course
    package = await export_package(db, org_id=org.id, course_id=source.id, **EXPORT_OPTIONS)
    assert package == await export_package(db, org_id=org.id, course_id=source.id, **EXPORT_OPTIONS)
    manifest, course, assets = _unzip(package)

    assert manifest["org_uuid"] == org.org_uuid
    assert manifest["course_uuid"] == course["course_uuid"] == source.course_uuid
    assert {key: manifest[key] for key in EXPORT_OPTIONS} == EXPORT_OPTIONS
    changed_clock = await export_package(
        db, org_id=org.id, course_id=source.id, **(EXPORT_OPTIONS | {"exported_at": "2026-01-03T03:04:05Z"}),
    )
    assert changed_clock != package
    assert _unzip(changed_clock)[0]["content_sha256"] == manifest["content_sha256"]
    assert course["published"] and not course["public"]
    assert course["drip_settings"] == {"enabled": True, "anchor": "enrollment"}
    assert course["chapters"][0]["drip_rule"]["delay_days"] == 2
    activities = course["chapters"][0]["activities"]
    assignments = [item["assignment"] for item in activities if item["assignment"]]
    assert (len(activities), len(assignments), sum(len(item["tasks"]) for item in assignments)) == (8, 6, 11)
    assert [item["order"] for item in activities] == list(range(8))
    assert activities[1]["published"] is False
    assert activities[0]["content"]["content"][0]["content"][0]["marks"][0]["attrs"]["href"].endswith(
        lesson.activity_uuid
    )
    assignment = assignments[0]
    code, quiz, form = assignment["tasks"]
    assert (code["max_grade_value"], code["contents"]["grading_mode"], code["assignment_task_uuid"]) == (
        80, "custom_weights", source_task.assignment_task_uuid,
    )
    assert code["contents"]["blanks"][0]["answer"] == "42"
    assert code["contents"]["template"] == "{{value}}"
    assert code["contents"]["solution_code"] == "const value = 42"
    assert [(test["hidden"], test["stdin"], test["expectedStdout"]) for test in code["contents"]["test_cases"]] == [
        (i > 1, str(i), "42") for i in range(4)
    ]
    assert quiz["contents"]["questions"][0]["options"][0]["assigned_right_answer"] is True
    assert form["contents"]["questions"][0]["blanks"][0]["correctAnswer"] == "red"
    assert assignments[1]["tasks"][0]["contents"]["correct_value"] == 8.5
    assert assignments[1]["tasks"][1]["contents"]["correct_answers"] == ["synthetic answer"]
    assert assignment["grading_type"] == "PERCENTAGE"
    assert assignment["pass_threshold_percentage"] == 70
    assert assignment["show_correct_answers"] and assignment["allow_retries"] and assignment["max_retries"] == 3
    assert assignment["solution_reveal"] == "AFTER_GRADING"
    assert assignment["ai_grading_task_instructions"] == {source_task.assignment_task_uuid: "Check behavior"}
    assert course["required_assignment_uuids"] == [assignment["assignment_uuid"]]
    assert assignment["peer_review"]["calibration_samples"][0]["scores"] == {"criterion": "pass"}
    assert assignment["peer_review"]["rubric"][0]["levels"][0]["points"] == 2
    assert _blob(assignment["solution_file"], assets) == (b"answer PDF", "answer.pdf")
    references = [item["tasks"][0]["reference_file"] for item in (assignments[2], assignments[5])]
    assert [_blob(ref, assets) for ref in references] == [
        (b"exercise ZIP 0", "practice.zip"), (b"exercise ZIP 1", "practice.zip"),
    ]
    assert _blob(course["thumbnail_image"], assets) == (LESSON_CONTENT, "cover.png")
    assert _blob(activities[1]["content"]["content"][1]["attrs"]["packageImage"], assets) == (
        LESSON_CONTENT, "image.png",
    )
    assert _blob(activities[0]["blocks"][0]["content"]["file_id"], assets) == (b"native image", "figure.png")
    assert list(assets.values()).count(LESSON_CONTENT) == 1
    translations = course["translations"]
    assert translations["languages"][0]["name"] == "Translated course"
    assert translations["chapters"][chapter.chapter_uuid]["en"]["name"] == "Translated chapter"
    translated = translations["activities"][lesson.activity_uuid]["en"]["content"]
    assert _blob(translated["content"][1]["attrs"]["packageImage"], assets) == (TRANSLATED_CONTENT, "image.png")
    translated_code = translations["activities"][_uuid("activity", 22)]["en"]["extra"]
    assert translated_code["tasks"][source_task.assignment_task_uuid] == {
        "title": "Translated task", "contents": {"explanation": "Translated explanation"},
    }
    serialized = json.dumps(course)
    for private in (
        "excluded-", "extra_metadata", '"org_id"', '"activity_id"', '"assignment_id"',
        "synthetic-outline-origin", "outlineAttachmentId",
    ):
        assert private not in serialized
    assert db.in_transaction()

    _, other_course, other_assets = _unzip(await export_package(db, org_id=org.id, course_id=other.id, **EXPORT_OPTIONS))
    assert other_course["name"] == "Second training day" and not other_assets
    assert other_course["course_uuid"] != course["course_uuid"]
    assert other_course["translations"]["activities"][_uuid("activity", 13)]["en"]["segments"] == {
        "s0": "Translated standalone page",
    }


async def test_collect_course_uses_callers_transaction_and_keeps_metadata_separate(db, org, teaching_course):
    course, chapter, lesson, _, _, _, _ = teaching_course
    course_id = course.id
    org_id = org.id
    next_chapter = await _insert(
        db, Chapter, course_id=course_id, org_id=org_id, chapter_uuid=_uuid("chapter", 3), name="Review",
        lock_type="authenticated",
        drip_rule={"mode": "immediate", "require_previous": True, "require_chapters": [chapter.chapter_uuid]},
    )
    await _insert(
        db, CourseChapter, chapter_id=next_chapter.id, course_id=course_id, org_id=org_id, order=2, **STAMP,
    )
    snapshot = await db.run_sync(collect_course, org_id=org_id, course_id=course_id)
    first, second = snapshot.course["chapters"]
    assert snapshot.metadata[lesson.activity_uuid] == _metadata()
    assert "extra_metadata" not in first["activities"][1]
    assert second["drip_rule"]["require_chapters"] == [first["chapter_uuid"]]
    assert second["drip_rule"]["require_previous"] is True
    assert second["lock_type"] == "authenticated"
    await export_package(db, org_id=org_id, course_id=course_id, **EXPORT_OPTIONS)
    await db.rollback()
    assert await db.get(Course, course_id) is None


@pytest.mark.parametrize(
    ("change", "reason", "location"),
    [
        ("missing-file", "missing_asset", "chapters[0].activities[2]"),
        ("missing-image", "missing_asset", "chapters[0].activities[1]"),
        ("external-embed", "unsupported_asset", "course.chapters[0].activities[1]"),
        ("expiry-link", "signed_url", "course.chapters[0].activities[1]"),
        ("custom-task", "unsupported_task", "chapters[0].activities[2].assignment.tasks[0]"),
        ("other-task", "unsupported_task", "chapters[0].activities[2].assignment.tasks[0]"),
        ("unknown-task", "unsupported_task", "chapters[0].activities[2].assignment.tasks[0]"),
        ("custom-activity", "unsupported_activity", "chapters[0].activities[1]"),
        ("cross-course-link", "cross_course_dependency", "course"),
    ],
)
async def test_package_rejects_incomplete_or_unsupported_source(db, org, teaching_course, change, reason, location):
    course, _, lesson, _, task, other, files = teaching_course
    if change == "missing-file":
        path = next(path for path in files if path.endswith("answer.pdf"))
        files[path] = b""
    elif change == "missing-image":
        lesson.extra_metadata = None
    elif change == "external-embed":
        lesson.content = _doc({"type": "blockEmbed", "attrs": {"externalUrl": "https://example.invalid/video"}})
    elif change == "expiry-link":
        link = {"type": "link", "attrs": {"href": "https://example.invalid/reference?token=excluded-signature"}}
        lesson.content = _doc(_paragraph("Expiring link", [link]))
    elif change == "unknown-task":
        await db.execute(
            text("UPDATE assignmenttask SET assignment_type = 'FUTURE' WHERE id = :id"), {"id": task.id}
        )
    elif change in ("custom-task", "other-task"):
        task.assignment_type = change.split("-")[0].upper()
    elif change == "custom-activity":
        lesson.activity_type = "TYPE_CUSTOM"
    else:
        href = f"/course/{other.course_uuid}/activity/{_uuid('activity', 13)}"
        lesson.content = _doc(_paragraph("Wrong course", [{"type": "link", "attrs": {"href": href}}]))
    await db.flush()
    with pytest.raises(PackageError) as raised:
        await export_package(db, org_id=org.id, course_id=course.id, **EXPORT_OPTIONS)
    assert raised.value.code == reason
    assert raised.value.location.startswith(location)


@pytest.mark.parametrize("new_type", ["CODE", "CUSTOM"])
async def test_package_aborts_if_snapshot_changes(db, org, teaching_course, monkeypatch, new_type):
    course, _, _, _, task, _, _ = teaching_course
    original_run_sync = db.run_sync
    calls = 0

    async def run_sync(fn, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            await db.execute(
                update(AssignmentTask).where(AssignmentTask.id == task.id).values(
                    assignment_type=new_type, max_grade_value=13
                ).execution_options(synchronize_session=False)
            )
        return await original_run_sync(fn, **kwargs)

    monkeypatch.setattr(db, "run_sync", run_sync)
    with pytest.raises(PackageError) as raised:
        await export_package(db, org_id=org.id, course_id=course.id, **EXPORT_OPTIONS)
    assert raised.value.code == "source_changed"
    assert calls == 2


@pytest.mark.parametrize(
    ("change", "reason", "location"),
    [
        ("wrong-owner", "course_not_found", "course"),
        ("non-object", "invalid_definition", "course.seo"),
        ("not-a-list", "invalid_definition", "chapters[0].activities[2].assignment.tasks[0]"),
        ("code-format", "unsupported_task", "chapters[0].activities[2].assignment.tasks[0]"),
        ("cross-scope", "cross_course_dependency", "chapters[0].activities[1]"),
        ("non-list-rule", "invalid_definition", "required_assignment_uuids"),
        ("missing-requirement", "cross_course_dependency", "required_assignment_uuids"),
        ("duplicate-activity", "invalid_definition", "activities"),
        ("orphan-chapter-translation", "cross_course_dependency", "translations.chapters"),
        ("orphan-activity-translation", "cross_course_dependency", "translations.activities"),
        ("unknown-parent-chapter", "cross_course_dependency", "activities"),
        ("missing-chapter", "missing_definition", "chapters[1]"),
        ("missing-activity", "missing_definition", "chapters[0].activities[1]"),
        ("unsupported-block", "unsupported_block", "chapters[0].activities[0].blocks[0]"),
        ("missing-assignment", "missing_definition", "chapters[0].activities[2].assignment"),
        ("wrong-activity-type", "unsupported_activity", "chapters[0].activities[2].assignment"),
        ("wrong-task-activity", "cross_course_dependency", "chapters[0].activities[2].assignment.tasks[0]"),
        ("wrong-peer-org", "cross_course_dependency", "chapters[0].activities[2].assignment.peer_review"),
    ],
)
async def test_package_rejects_inconsistent_database_rows(db, org, teaching_course, change, reason, location):
    course, _, lesson, linked, task, other, _ = teaching_course
    org_id = org.id
    if change == "wrong-owner":
        org_id = 999
    elif change == "non-object":
        course.seo = "invalid"
    elif change == "not-a-list":
        task.contents = task.contents | {"test_cases": {}}
    elif change == "code-format":
        task.contents = task.contents | {"format": "unknown"}
    elif change == "cross-scope":
        lesson.course_id = other.id
    elif change in ("non-list-rule", "missing-requirement"):
        required = "not a list" if change == "non-list-rule" else [_uuid("assignment", 999)]
        await db.execute(update(CourseCompletionRule).values(required_assignment_uuids=required))
    elif change == "duplicate-activity":
        lesson.activity_uuid = linked.activity_uuid
    elif change == "orphan-chapter-translation":
        await db.execute(update(ChapterTranslation).values(locale="de"))
    elif change == "orphan-activity-translation":
        await db.execute(update(ActivityTranslation).where(ActivityTranslation.activity_id == lesson.id).values(locale="de"))
    elif change == "unknown-parent-chapter":
        await db.execute(update(ChapterActivity).where(ChapterActivity.activity_id == lesson.id).values(chapter_id=999))
    elif change == "missing-chapter":
        await _insert(
            db, CourseChapter, chapter_id=999, org_id=org.id, course_id=course.id, order=2, **STAMP
        )
    elif change == "missing-activity":
        await db.execute(update(ChapterActivity).where(ChapterActivity.activity_id == lesson.id).values(activity_id=999))
    elif change == "unsupported-block":
        await db.execute(update(Block).values(block_type=BlockTypeEnum.BLOCK_CUSTOM))
    elif change == "missing-assignment":
        await db.execute(delete(Assignment).where(Assignment.id == task.assignment_id))
    elif change == "wrong-activity-type":
        await db.execute(update(Activity).where(Activity.id == task.activity_id).values(
            activity_type=ActivityTypeEnum.TYPE_DYNAMIC, activity_sub_type=ActivitySubTypeEnum.SUBTYPE_DYNAMIC_PAGE,
        ))
    elif change == "wrong-task-activity":
        task.activity_id = lesson.id
    elif change == "wrong-peer-org":
        await db.execute(update(AssignmentPeerReviewSettings).values(org_id=999))
    await db.flush()
    with pytest.raises(PackageError) as raised:
        await export_package(db, org_id=org_id, course_id=course.id, **EXPORT_OPTIONS)
    assert (raised.value.code, raised.value.location) == (reason, location)


async def test_standard_export_still_omits_instructor_answers(db, org, teaching_course, monkeypatch):
    course, _, _, _, _, _, _ = teaching_course
    monkeypatch.setattr(export_service, "list_directory", lambda _path: [])
    course_data, chapters = await export_service._load_course_export_data(course, db)
    path = export_service._build_export_zip([(course.course_uuid, course.name, course_data, chapters)], org.org_uuid)
    try:
        with ZipFile(path) as archive:
            files = b"".join(archive.read(name) for name in archive.namelist())
            assert b"Translated course" in files
            assert b"Worked answer" not in files
            assert b"expectedStdout" not in files
            assert b"required_assignment_uuids" not in files
    finally:
        Path(path).unlink()


def test_archive_media_uses_verified_activity_map_and_private_files(monkeypatch, tmp_path):
    import io
    import json
    import zipfile
    from types import SimpleNamespace
    from uuid import uuid4

    import pytest
    from src.services.courses.transfer import package_assets as media
    from src.services.courses.transfer.package_format import PackageError, build_package, digest
    from src.services.media import outline_images

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(media.storage_utils, "get_content_delivery_type", lambda: "filesystem")
    attachment = str(uuid4())
    key = f"uploads/{uuid4()}/{attachment}/image.png"
    image_bytes = b"\x89PNG\r\n\x1a\nfixture"
    seen = []

    def read_object(**kwargs):
        seen.append(kwargs)
        return {"Body": io.BytesIO(image_bytes), "ContentLength": len(image_bytes)}

    store = SimpleNamespace(bucket="test-bucket", client=SimpleNamespace(get_object=read_object))
    monkeypatch.setattr(outline_images, "get_outline_images", lambda: store)
    metadata = {"a1": {"outline": {"images": {attachment: {"objectKey": key, "contentType": "image/png"}}}}}

    def image():
        return {"type": "blockImage", "attrs": {"outlineAttachmentId": attachment}}

    activity = {"activity_uuid": "a1", "activity_type": "TYPE_DYNAMIC", "content": [image()]}
    task = {"assignment_task_uuid": "t1", "reference_file": "practice.zip"}
    exercise = {"activity_uuid": "a2", "activity_type": "TYPE_ASSIGNMENT",
                "assignment": {"assignment_uuid": "as1", "solution_file": "answer.pdf", "tasks": [task]}}
    course = {"course_uuid": "c1", "public": False, "published": True,
              "chapters": [{"activities": [activity, exercise]}],
              "translations": {"activities": {"a1": {"fr": {"content": [image()]}}}}}
    directory = tmp_path / "content/orgs/o1/courses/c1/activities/a2/assignments/as1"
    for rel, data in (("solution/answer.pdf", b"model"), ("tasks/t1/practice.zip", b"practice"),
                      ("tasks/t1/subs/user.txt", b"never-export")):
        item = directory / rel
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(data)

    assets = media.collect_assets(course, org_uuid="o1", metadata=metadata)
    assert set(assets.values()) == {image_bytes, b"model", b"practice"}
    assert seen == [{"Bucket": "test-bucket", "Key": key}] * 2
    options = dict(org_uuid="o1", version="v1", revision="r1", exported_at="2026-01-01T00:00:00Z")
    raw = build_package(course, assets, **options)
    assert raw == build_package(course, assets, **options)
    assert attachment.encode() not in raw and b"never-export" not in raw
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        assert package.read("assets/" + digest(image_bytes)) == image_bytes
        doc = json.loads(package.read("course.json"))
        image_ref = doc["translations"]["activities"]["a1"]["fr"]["content"][0]["attrs"]["packageImage"]
        assert media.parse_reference(image_ref)[0] == digest(image_bytes)
        assert media.parse_reference(task["reference_file"])[1] == "practice.zip"
    monkeypatch.setattr(outline_images, "get_outline_images", lambda: None)
    missing = {"course_uuid": "c1", "chapters": [{"activities": [
        {"activity_uuid": "a1", "activity_type": "TYPE_DYNAMIC", "content": image()}]}]}
    with pytest.raises(PackageError, match="missing_asset"):
        media.collect_assets(missing, org_uuid="o1", metadata=metadata)


def test_archive_media_refuses_incomplete_shared_or_unsafe_sources(monkeypatch, tmp_path):
    import pytest
    from src.services.courses.transfer import package_assets as media
    from src.services.courses.transfer.package_format import PackageError

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(media.storage_utils, "get_content_delivery_type", lambda: "filesystem")
    source = tmp_path / "content/orgs/o1/courses/c1/thumbnails"
    source.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.write_bytes(b"other organization")
    (source / "link.png").symlink_to(outside)
    for name in ("link.png", "../outside", "https://example.test/image.png", "missing.png"):
        with pytest.raises(PackageError):
            media.collect_assets({"course_uuid": "c1", "chapters": [], "thumbnail_image": name},
                                 org_uuid="o1", metadata={})
    for doc in ({"source": "![x](https://example.test/image)"}, {"src": "http://example.test/video"},
                {"url": "https://example.test/?X-Amz-Signature=hidden"}):
        with pytest.raises(PackageError):
            media.check_embedded(doc)
    blobs = iter([b"first", b"second"])
    monkeypatch.setattr(media, "_read_file", lambda _: next(blobs))
    with pytest.raises(PackageError, match="asset_changed"):
        media.collect_assets({"course_uuid": "c1", "chapters": [], "thumbnail_image": "cover.png"},
                             org_uuid="o1", metadata={})


def test_package_limits_and_file_naming(monkeypatch):
    import pytest
    from src.services.courses.transfer import package_assets as media, package_format as fmt

    row = {"course_uuid": "course_c", "published": False, "public": False}
    options = dict(org_uuid="org_o", version="v1", revision="r1", exported_at="2026-01-01T00:00:00Z")
    with pytest.raises(fmt.PackageError, match="invalid_json"):
        fmt.canonical({"value": float("nan")})
    with pytest.raises(fmt.PackageError, match="invalid_asset"):
        fmt.build_package(row, {"a"*64: b"not the expected file"}, **options)
    with pytest.raises(fmt.PackageError, match="invalid_asset"):
        media.parse_reference("untrusted/name")
    with monkeypatch.context() as patch:
        patch.setattr(fmt, "MAX_FILES", 1)
        with pytest.raises(fmt.PackageError, match="package_limit"):
            fmt.build_package(row, {}, **options)
    monkeypatch.setattr(fmt, "MAX_TOTAL_BYTES", 150)
    with pytest.raises(fmt.PackageError, match="package_limit"):
        fmt.build_package(row, {}, **options)
    monkeypatch.setattr(media, "MAX_TOTAL_BYTES", 5)
    monkeypatch.setattr(media, "MAX_FILE_BYTES", 6)
    for blob, reason in ((b"", "missing_asset"), (b"123456", "package_limit"), (b"1234567", "asset_size")):
        monkeypatch.setattr(media, "_read_file", lambda path: blob)
        with pytest.raises(fmt.PackageError, match=reason):
            media.collect_assets(dict(row, thumbnail_image="logo.png"), org_uuid="o", metadata={})


def test_package_reads_bounded_originals_and_closes_streams(monkeypatch):
    import io
    from types import SimpleNamespace
    from uuid import uuid4

    import pytest
    from src.services.courses.transfer import package_assets as media
    from src.services.courses.transfer.package_format import PackageError
    from src.services.media import outline_images

    ref = str(uuid4())
    mapping = {"outline": {"images": {ref: {
        "objectKey": f"uploads/{uuid4()}/{ref}/letter.png", "contentType": "image/png",
    }}}}
    streams = []
    size = 3

    def fetch(**kwargs):
        streams.append(io.BytesIO(b"abc"))
        return {"ContentLength": size, "Body": streams[-1]}

    client = SimpleNamespace(get_object=fetch)
    monkeypatch.setattr(media.storage_utils, "get_content_delivery_type", lambda: "s3api")
    monkeypatch.setattr(media.storage_utils, "get_storage_client", lambda: client)
    monkeypatch.setattr(media.storage_utils, "get_s3_bucket_name", lambda: "courses")
    monkeypatch.setattr(outline_images, "get_outline_images", lambda: SimpleNamespace(bucket="images", client=client))
    with pytest.raises(ValueError, match="invalid_outline_image"):
        media.read_outline_image(mapping, "invalid", maximum=4)
    monkeypatch.setattr(media, "MAX_FILE_BYTES", 4)
    assert media._read_file("image.png") == b"abc"
    for size in (5, 2):
        with pytest.raises(ValueError):
            media.read_outline_image(mapping, ref, maximum=4)
        with pytest.raises(PackageError):
            media._read_file("image.png")
    assert all(stream.closed for stream in streams)


def test_archive_blocks_and_attachments_resolve_by_activity(monkeypatch):
    import pytest
    from src.services.courses.transfer import package_assets as media
    from src.services.courses.transfer.package_format import PackageError, digest

    def collect(*activities):
        return media.collect_assets(
            {"course_uuid": "c1", "chapters": [{"activities": activities}]}, org_uuid="o1", metadata={})

    monkeypatch.setattr(media, "_read_file", lambda path: path.encode())
    pdf = {"activity_type": "TYPE_DOCUMENT", "activity_uuid": "a1", "content": {"filename": "doc.pdf"}}
    block = {"block_type": "BLOCK_IMAGE", "block_uuid": "b1",
             "content": {"file_id": "figure", "file_format": "png"}}
    image = {"type": "blockImage", "attrs": {"blockObject": {"id": 123, "block_uuid": "b1"}}}
    doc = {"activity_type": "TYPE_DYNAMIC", "activity_uuid": "a2", "content": [image], "blocks": [block]}
    assets = collect(pdf, doc)
    path = b"content/orgs/o1/courses/c1/activities/a2/dynamic/blocks/imageBlock/b1/figure.png"
    assert assets[digest(path)] == path
    assert len(assets) == 2 and image["attrs"]["blockObject"] == block
    assert "id" not in image["attrs"]["blockObject"]
    with pytest.raises(PackageError, match="missing_asset"):
        collect(dict(pdf, content={}))
    with pytest.raises(PackageError, match="unsupported_asset"):
        collect(dict(doc, blocks=[dict(block, block_type="UNKNOWN")]))
    with pytest.raises(PackageError, match="unsupported_asset"):
        media.check_embedded({"type": "blockEmbed"})
    for attrs, reason in (({"outlineAttachmentId": 123}, "invalid_asset"),
                          ({"outlineAttachmentId": "unknown"}, "missing_asset"),
                          ({"externalUrl": "https://example.test/image"}, "external_asset")):
        with pytest.raises(PackageError, match=reason):
            collect(dict(doc, blocks=[], content={"type": "blockImage", "attrs": attrs}))


def test_markdown_literals_and_rendered_assets():
    from src.services.courses.transfer.package_assets import check_embedded
    from src.services.courses.transfer.package_format import PackageError
    for source in ("new WeakMap<object, string>()", "`Array<object>`", "<img src='example'>",
                   "```md\n![alt](https://example.org/a.png)\n```", "`?token=YOUR_TOKEN`"):
        check_embedded({"type": "blockRichMarkdown", "attrs": {"source": source}})
    check_embedded({"type": "text", "text": "![example](image.jpg)"})
    for document in (
        {"source": "![alt][id]\n\n[id]: https://example.org/a.png"},
        {"source": "[link](https://example.org/?token=secret)"},
        {"source": "https://example.org/?signature=expired"},
        {"html": "<iframe src='https://example.org'>"},
        {"sqliteDbPath": "orgs/other/secret.db"}, {"og_image": "example.png"}, {"avatarUrl": "/photo"},
        *({"type": kind} for kind in ("blockH5P", "imageCompare", "gallery", "fileCard")),
    ):
        with pytest.raises(PackageError):
            check_embedded(document)


async def test_display_metadata_is_portable_but_incomplete_videos_are_refused(db, org):
    from src.services.courses.transfer.package_export import collect_course
    from src.services.courses.transfer.package_format import PackageError
    course, chapter = await _chapter(db, org, 20, "Course")
    act = await _activity(db, chapter, 25, 1, extra_metadata=_metadata() | {"reader_layout": "sections"})
    await db.flush()
    snapshot = await db.run_sync(collect_course, org_id=org.id, course_id=course.id)
    row = snapshot.course["chapters"][0]["activities"][0]
    assert row["display"] == {"reader_layout": "sections", "executable_examples": True}
    assert "synthetic-outline-origin" not in str(row)
    act.activity_type, act.activity_sub_type = "TYPE_VIDEO", "SUBTYPE_VIDEO_HOSTED"
    for field in ("captions", "chapters", "thumbnail"):
        act.extra_metadata = {field: {"filename": "asset"}}
        await db.flush()
        with pytest.raises(PackageError, match="unsupported_asset"):
            await db.run_sync(collect_course, org_id=org.id, course_id=course.id)


def test_sqlite_and_inline_images_are_scoped_and_packaged(monkeypatch):
    from src.services.courses.transfer import package_assets as media
    from src.services.courses.transfer.package_format import PackageError
    sql = "orgs/o/courses/c/activities/a/dynamic/blocks/codePlayground/block/"
    image = "/api/v1/courses/c/activities/a/outline-images/" + ATTACHMENTS[0]
    monkeypatch.setattr(media, "read_outline_image", lambda *args, **kwargs: b"pic")
    monkeypatch.setattr(media, "_read_file", lambda path: b"sql" if "codePlayground" in path else b"pic")

    def make(db_path, url):
        attrs = {"sqliteDbPath": db_path, "source": f"![a]({url})"}
        activity = {"activity_uuid": "a", "activity_type": "TYPE_DYNAMIC",
                    "content": {"type": "blockRichMarkdown", "attrs": attrs}}
        files = media.collect_assets({"course_uuid": "c", "chapters": [{"activities": [activity]}]},
                                     org_uuid="o", metadata={"a": _metadata()})
        return attrs, files

    attrs, files = make(sql + "sample.db", image)
    assert set(files.values()) == {b"sql", b"pic"} and "orgs/o" not in str(attrs)
    local = "/content/orgs/o/courses/c/activities/a/dynamic/blocks/imageBlock/inline_"
    assert make(sql + "sample.db", local + media.digest(b"pic") + "/image.png") == (attrs, files)
    for db_path, url in (("elsewhere", image), (sql + "file.txt", image),
                         (sql + "file.db", "https://example.org/image.png"),
                         (sql + "file.db", local + "wrong/image.png")):
        with pytest.raises(PackageError):
            make(db_path, url)


def test_several_inline_images_in_one_text_are_read_back_separately(monkeypatch):
    from src.services.courses.transfer import package_assets as media
    base = "/content/orgs/o/courses/c/activities/a/dynamic/blocks/imageBlock/inline_"
    urls = [f"{base}{media.digest(name)}/image.png" for name in (b"one", b"two")]
    stored = dict(zip((url[1:] for url in urls), (b"one", b"two")))
    monkeypatch.setattr(media, "_read_file", stored.__getitem__)
    content = {"type": "blockRichMarkdown", "attrs": {"source": "".join(f"![a]({url})" for url in urls)}}
    activity = {"activity_uuid": "a", "activity_type": "TYPE_DYNAMIC", "content": content}
    files = media.collect_assets({"course_uuid": "c", "chapters": [{"activities": [activity]}]}, org_uuid="o", metadata={})
    assert set(files.values()) == {b"one", b"two"}
