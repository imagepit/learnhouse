"""Transactional snapshots and the jobs that reference their private payloads."""

import base64
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, delete, insert, inspect, select, update
from sqlalchemy.orm import Session, undefer

from src.core.events import database
from src.db.courses.activities import Activity
from src.db.courses.assignments import (
    Assignment,
    AssignmentTask,
    AssignmentUserSubmission,
)
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CourseCompletionRule
from src.db.courses.peer_reviews import AssignmentPeerReviewSettings
from src.db.courses.translations import ActivityTranslation, CourseTranslation
from src.db.imagepit_packages import (
    PackageClassification,
    PackageJob,
    PackageSettings,
    PackageVersion,
)
from src.db.organizations import Organization
from src.services.courses import package_jobs
from src.services.courses.activities import collab
from src.services.courses.transfer import package_assets
from src.services.courses.transfer.package_check import check_package
from src.tests.conftest import _sqlite_schema_script
from src.tests.services.test_package_export import (
    STAMP,
    _activity,
    _chapter,
    _doc,
    _insert,
    _paragraph,
    _uuid,
)


def _page(text):
    return _doc(_paragraph(text))


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=1700000000.0)
    monkeypatch.setattr(database, "_package_now", lambda: clock.now)
    return clock


@pytest.fixture
async def source(db, org):
    course, chapter = await _chapter(db, org, 1, "Transactional course")
    course.published = False
    activity = await _activity(db, chapter, 10, 1, content=_page("Original lesson"))
    await db.commit()
    return course, chapter, activity


@pytest.fixture
async def approved(db, org, source, clock):
    course, _, _ = source
    settings = PackageSettings(
        org_id=org.id, enabled=True, destination="training-backups", generation=1,
        approved_by=1, approved_at=clock.now,
    )
    classification = PackageClassification(org_id=org.id, course_uuid=course.course_uuid)
    db.add(settings)
    db.add(classification)
    await db.commit()
    return settings, classification


async def _versions(db):
    return (await db.scalars(
        select(PackageVersion).options(undefer(PackageVersion.payload)).order_by(PackageVersion.id)
    )).all()


async def _jobs(db):
    return (await db.scalars(select(PackageJob).order_by(PackageJob.id))).all()


async def _settle(db):
    """End the quiet period of every waiting edit, the way the periodic worker does."""
    while await db.run_sync(package_jobs.finalize_candidates, now=database._package_now() + 300):
        await db.commit()


def _checked(version):
    return check_package(version.payload, expected_sha256=version.sha256, org_uuid=version.org_uuid)


def _lesson(version):
    return _checked(version).course["chapters"][0]["activities"][0]


async def test_first_publication_and_multiple_flushes_pin_distinct_payloads(db, source, approved, clock):
    course, _, activity = source
    course.published = True
    await db.flush()
    activity.content = _page("First published lesson")
    await db.flush()
    assert await _versions(db) == []
    await db.commit()
    first, = await _versions(db)
    assert first.origin == "publish" and first.created_at == clock.now
    assert first.status == "queued" and first.actor_id is None
    assert _lesson(first)["content"] == _page("First published lesson")
    assert _checked(first).manifest["version"] == first.version
    assert _checked(first).manifest["revision"] == first.revision
    assert first.size == len(first.payload)

    activity.content = _page("Uncommitted change")
    await db.flush()
    activity.content = _page("Second published lesson")
    await db.commit()
    await _settle(db)
    old, new = await _versions(db)
    assert old.version == first.version and _lesson(old)["content"] == _page("First published lesson")
    assert new.origin == "edit" and _lesson(new)["content"] == _page("Second published lesson")
    assert old.content_sha256 != new.content_sha256
    assert [job.version for job in await _jobs(db)] == [old.version, new.version]

    activity.content = _page("Temporary edit")
    await db.flush()
    activity.content = _page("Second published lesson")
    await db.commit()
    await _settle(db)
    assert len(await _versions(db)) == 2

    await db.execute(delete(Course).where(Course.id == course.id))
    await db.commit()
    assert [version.version for version in await _versions(db)] == [old.version, new.version]


async def test_drafts_unconfigured_disabled_and_restore_skip_snapshot_work(db, source, approved, clock, org, monkeypatch):
    course, _, activity = source
    settings, _ = approved
    calls = []
    monkeypatch.setattr(package_jobs, "collect_course", lambda *args, **kwargs: calls.append(kwargs))
    activity.content = _page("Draft edit")
    await db.commit()
    assert not calls

    settings.enabled = False
    course.published = True
    await db.commit()
    assert not calls
    await db.delete(settings)
    activity.content = _page("Unconfigured edit")
    await db.commit()
    assert not calls

    db.add(PackageSettings(org_id=org.id, enabled=True, generation=2, approved_by=1, approved_at=clock.now))
    db.info["package_restore"] = True
    activity.content = _page("Restored edit")
    await db.flush()
    await db.execute(update(Activity).where(Activity.id == activity.id).values(name="Restored name"))
    await db.commit()
    db.info.pop("package_restore")
    assert not calls
    assert await _jobs(db) == []


async def test_bulk_definitions_and_required_rule_are_captured_individually(db, source, approved, regular_user):
    course, chapter, _ = source
    activity = await _activity(db, chapter, 12, 2, kind="ASSIGNMENT")
    parent = {"org_id": course.org_id, "course_id": course.id, "chapter_id": chapter.id, "activity_id": activity.id}
    assignment = await _insert(
        db, Assignment, **parent, **STAMP,
        assignment_uuid=_uuid("assignment", 1), title="Exercise", description="A test exercise",
        grading_type="PERCENTAGE", published=True,
    )
    task = await _insert(
        db, AssignmentTask, **parent, **STAMP,
        assignment_id=assignment.id, assignment_task_uuid=_uuid("task", 1), assignment_type="NUMBER_ANSWER",
        title="Question", description="Enter a number", hint="", contents={"correct_value": 2}, max_grade_value=10,
    )
    await db.execute(update(Course).where(Course.id == course.id).values(published=True))
    await db.commit()
    first, = await _versions(db)
    assert first.origin == "publish"

    await db.execute(update(AssignmentTask), [{"id": task.id, "contents": {"correct_value": 3}}])
    await db.execute(update(Assignment).where(Assignment.id == assignment.id).values(title="Revised exercise"))
    await db.commit()
    await _settle(db)
    second = (await _versions(db))[1]
    exercise = _checked(second).course["chapters"][0]["activities"][1]["assignment"]
    assert exercise["title"] == "Revised exercise"
    assert exercise["tasks"][0]["contents"]["correct_value"] == 3

    await db.execute(insert(CourseCompletionRule).values(
        course_id=course.id, required_assignment_uuids=[assignment.assignment_uuid],
    ))
    await db.commit()
    await _settle(db)
    third = (await _versions(db))[2]
    assert _checked(third).course["required_assignment_uuids"] == [assignment.assignment_uuid]

    await db.execute(insert(AssignmentPeerReviewSettings).values(
        assignment_id=assignment.id, org_id=course.org_id, enabled=True,
        anonymity="double_blind", score_mode="feedback_only", rubric=[], calibration_samples=[], **STAMP,
    ))
    await db.commit()
    await _settle(db)
    fourth = (await _versions(db))[3]
    assert _checked(fourth).course["chapters"][0]["activities"][1]["assignment"]["peer_review"]["enabled"]
    peer = (await db.scalars(select(AssignmentPeerReviewSettings))).one()
    peer.reviews_required = 5
    await db.commit()
    await _settle(db)
    assert _checked((await _versions(db))[4]).course["chapters"][0]["activities"][1]["assignment"]["peer_review"]["reviews_required"] == 5

    await db.execute(update(AssignmentPeerReviewSettings).where(AssignmentPeerReviewSettings.id == peer.id).values(
        assignment_id=assignment.id, reviews_required=6,
    ))
    await db.commit()
    await _settle(db)
    assert _checked((await _versions(db))[5]).course["chapters"][0]["activities"][1]["assignment"]["peer_review"]["reviews_required"] == 6

    db.add(AssignmentUserSubmission(
        assignment_id=assignment.id, user_id=regular_user.id,
        assignmentusersubmission_uuid="synthetic-submission", grade=50, **STAMP,
    ))
    await db.execute(update(Activity).where(Activity.id == activity.id).values(update_date="2026-03-01"))
    await db.commit()
    activity.update_date = "2026-03-02"
    await db.commit()
    await _settle(db)
    assert len(await _versions(db)) == 6

    await db.execute(delete(CourseCompletionRule).where(CourseCompletionRule.course_id == course.id))
    await db.commit()
    await _settle(db)
    assert _checked((await _versions(db))[6]).course["required_assignment_uuids"] == []


async def test_rollback_and_savepoints_only_capture_committed_edits(db, source, approved):
    course, chapter, activity = source
    course.published = True
    await db.commit()
    activity.content = _page("Rolled back content")
    await db.flush()
    await db.rollback()
    assert len(await _versions(db)) == 1

    await db.refresh(chapter)
    await db.refresh(activity)
    chapter.name = "Root edit"
    await db.flush()
    nested = await db.begin_nested()
    activity.content = _page("Discarded savepoint")
    database.note_package_edit(db.sync_session, activity.course_id, origin="collab")
    await db.flush()
    await nested.rollback()
    await db.commit()
    await _settle(db)
    second = (await _versions(db))[1]
    assert second.origin == "edit" and _lesson(second)["content"] == _page("Original lesson")

    await db.refresh(activity)
    async with db.begin_nested():
        activity.content = _page("Released savepoint")
        database.note_package_edit(db.sync_session, activity.course_id, origin="collab")
        await db.flush()
    await db.commit()
    third = (await _versions(db))[2]
    assert third.status == "candidate" and third.origin == "collab"
    assert await db.run_sync(package_jobs.finalize_candidates, now=third.ready_at) == 1
    await db.commit()
    assert _lesson(third)["content"] == _page("Released savepoint")


async def test_collab_and_translation_share_a_quiet_period_and_explicit_save(db, source, approved, clock):
    course, _, activity = source
    course.published = True
    await db.commit()
    await db.execute(insert(CourseTranslation), [
        {"course_id": course.id, "org_id": course.org_id, "locale": "en", "status": "draft"},
        {"course_id": course.id, "org_id": course.org_id, "locale": "de", "status": "draft"},
    ])
    await db.execute(insert(ActivityTranslation.__table__).values([
        {"course_id": course.id, "org_id": course.org_id, "activity_id": activity.id, "locale": "en",
         "content": _page("Initial translation"), "status": "draft", "version": 1},
    ]))
    await db.commit()
    await _settle(db)
    start = clock.now
    ydoc = base64.b64encode(b"state").decode()
    await collab.put_collab_state(
        activity.activity_uuid, collab.CollabStateWrite(base_version=1, ydoc_b64=ydoc, content=_page("Room edit")), db,
    )
    assert len(await _jobs(db)) == 2
    candidate = (await _versions(db))[-1]
    assert candidate.status == "candidate" and candidate.ready_at == start + 300

    clock.now = start + 10
    await collab.put_collab_state(
        activity.activity_uuid, collab.CollabStateWrite(base_version=2, ydoc_b64=ydoc, content=_page("Room edit")), db,
    )
    unchanged = (await _versions(db))[-1]
    assert unchanged.version == candidate.version and unchanged.ready_at == start + 300

    clock.now = start + 20
    with pytest.raises(HTTPException) as exc:
        await collab.put_translation_collab_state(
            activity.activity_uuid, "en",
            collab.CollabStateWrite(base_version=0, ydoc_b64=ydoc, content=_page("Conflict")), db,
        )
    assert exc.value.status_code == 409
    await db.rollback()
    await db.refresh(activity)
    assert (await _versions(db))[-1].ready_at == start + 300

    clock.now = start + 100
    await collab.put_translation_collab_state(
        activity.activity_uuid, "en",
        collab.CollabStateWrite(base_version=1, ydoc_b64=ydoc, content=_page("Fresh translation")), db,
    )
    candidate = (await _versions(db))[-1]
    assert candidate.status == "candidate" and candidate.ready_at == start + 400
    assert json.loads(candidate.payload)["course"]["chapters"][0]["activities"][0]["content"] == _page("Room edit")
    assert b"Fresh translation" in candidate.payload
    assert await db.run_sync(package_jobs.finalize_candidates, now=start + 399) == 0
    assert await db.run_sync(package_jobs.finalize_candidates, now=start + 400) == 1
    await db.commit()
    assert (await _jobs(db))[-1].version == candidate.version
    assert await db.run_sync(package_jobs.finalize_candidates, now=start + 401) == 0

    clock.now = start + 500
    await collab.put_collab_state(
        activity.activity_uuid, collab.CollabStateWrite(base_version=3, ydoc_b64=ydoc, content=_page("Next room edit")), db,
    )
    before = len(await _jobs(db))
    clock.now += 1
    await collab.put_collab_state(
        activity.activity_uuid, collab.CollabStateWrite(
            base_version=4, ydoc_b64=ydoc, content=_page("Next room edit"), checkpoint={"label": "Explicit", "user_id": 1},
        ), db,
    )
    assert len(await _jobs(db)) == before + 1
    assert (await _versions(db))[-1].status == "queued"
    assert await db.run_sync(package_jobs.finalize_candidates, now=clock.now + 300) == 0


async def test_ordinary_edits_share_a_quiet_period(db, source, approved, clock):
    course, chapter, activity = source
    course.published = True
    await db.commit()
    start = clock.now
    # A bulk rewrite commits page by page and touches other course rows as well.
    for index in range(5):
        clock.now = start + index * 299
        activity.content = _page(f"Rewritten {index}")
        chapter.name = f"Chapter {index}"
        await db.commit()
    published, waiting = await _versions(db)
    assert (waiting.status, waiting.origin, waiting.ready_at) == ("candidate", "edit", clock.now + 300)
    assert len(await _jobs(db)) == 1
    assert await db.run_sync(package_jobs.finalize_candidates, now=clock.now + 299) == 0
    await _settle(db)
    published, saved = await _versions(db)
    assert (saved.status, saved.origin, saved.created_at) == ("queued", "edit", clock.now)
    assert _lesson(saved)["content"] == _page("Rewritten 4")
    assert _checked(saved).course["chapters"][0]["name"] == "Chapter 4"

    clock.now += 300
    activity.content = _page("Next session")
    await db.commit()
    await _settle(db)
    versions = await _versions(db)
    assert [_lesson(version)["content"] for version in versions[1:]] == [_page("Rewritten 4"), _page("Next session")]
    assert [job.version for job in await _jobs(db)] == [version.version for version in versions]


@pytest.mark.parametrize("action", ["manual", "named", "publish"])
async def test_saving_at_once_replaces_a_waiting_edit(db, source, approved, clock, action):
    course, _, activity = source
    course.published = True
    await db.commit()
    activity.content = _page("Waiting edit")
    await db.commit()
    assert (await _versions(db))[-1].status == "candidate"
    clock.now += 10
    if action == "manual":
        await db.run_sync(
            package_jobs.capture, org_id=course.org_id, course_id=course.id, origin="manual", now=clock.now,
            actor_id=41, operation_id="save-now",
        )
    elif action == "named":
        database.note_package_edit(db.sync_session, course.id, origin="edit")
    else:
        course.published = False
        await db.commit()
        assert (await _versions(db))[-1].status == "candidate"
        course.published = True
    await db.commit()
    _, saved = await _versions(db)
    assert (saved.status, saved.origin) == ("queued", "edit" if action == "named" else action)
    assert _lesson(saved)["content"] == _page("Waiting edit")
    await _settle(db)
    assert len(await _versions(db)) == len(await _jobs(db)) == 2


async def test_naming_unchanged_content_adds_no_version(db, source, approved, clock):
    course, _, activity = source
    course.published = True
    await db.commit()
    published = activity.content
    activity.content = _page("Undone edit")
    await db.commit()
    activity.content = published
    database.note_package_edit(db.sync_session, course.id, origin="edit")
    await db.commit()
    await _settle(db)
    assert [version.origin for version in await _versions(db)] == ["publish"]


async def test_a_waiting_edit_outlives_unpublishing_and_deletion(db, source, approved, clock):
    course, _, activity = source
    course.published = True
    await db.commit()
    activity.content = _page("Last public lesson")
    await db.commit()
    course.published = False
    await db.commit()
    await db.execute(delete(Course).where(Course.id == course.id))
    await db.commit()
    await _settle(db)
    _, saved = await _versions(db)
    assert saved.status == "queued" and _lesson(saved)["content"] == _page("Last public lesson")


async def test_due_candidate_survives_later_edit_without_periodic_worker(db, source, approved, clock):
    course, _, activity = source
    course.published = True
    await db.commit()
    for increment, text in ((0, "First quiet version"), (301, "Second quiet version")):
        clock.now += increment
        activity.content = _page(text)
        database.note_package_edit(db.sync_session, activity.course_id, origin="collab")
        await db.commit()
    _, first, second = await _versions(db)
    assert first.status == "preparing" and second.status == "candidate"
    assert await db.run_sync(package_jobs.finalize_candidates, now=clock.now) == 1
    await db.commit()
    assert first.status == "queued" and _lesson(first)["content"] == _page("First quiet version")
    assert json.loads(second.payload)["course"]["chapters"][0]["activities"][0]["content"] == _page("Second quiet version")
    assert len(await _jobs(db)) == 2


@pytest.mark.parametrize(
    ("destination", "category", "year", "reason"),
    [(None, "annual", None, "destination_missing"), ("assigned-target", None, None, "classification_missing"),
     ("assigned-target", "newhire", None, "year_missing"), ("assigned-target", "newhire", 2026, None)],
)
async def test_missing_configuration_keeps_retriable_payload(db, source, approved, destination, category, year, reason):
    course, _, _ = source
    settings, classification = approved
    settings.destination = destination
    if category is None:
        await db.delete(classification)
    else:
        classification.category = category
        classification.year = year
    course.published = True
    await db.commit()
    version, = await _versions(db)
    job, = await _jobs(db)
    assert version.reason == job.reason == reason
    assert version.status == job.status == ("unsaved" if reason else "queued")
    assert _lesson(version)["content"] == _page("Original lesson")
    assert version.destination == destination and version.generation == settings.generation
    if reason:
        assert job.events[-1]["reason"] == reason


async def test_snapshot_failure_is_sanitized_and_never_substituted(db, source, approved):
    course, _, activity = source
    course.published = True
    course.thumbnail_image = "synthetic-unavailable.png"
    await db.commit()
    failed, = await _versions(db)
    assert (failed.status, failed.reason, failed.payload) == ("unsaved", "snapshot_unavailable", None)
    assert (failed.sha256, failed.content_sha256, failed.size) == ("", "", 0)

    course.thumbnail_image = None
    activity.content = _page("New revision")
    await db.commit()
    await _settle(db)
    failed, replacement = await _versions(db)
    assert failed.payload is None and failed.version != replacement.version
    assert _lesson(replacement)["content"] == _page("New revision")


async def test_manual_capture_accepts_draft_and_keeps_each_operation(db, source, approved, clock):
    course, _, _ = source
    arguments = {"org_id": course.org_id, "course_id": course.id, "origin": "manual", "now": clock.now}
    with pytest.raises(ValueError, match="operation_id_required"):
        await db.run_sync(package_jobs.capture, **arguments)
    assert await db.run_sync(package_jobs.capture, **(arguments | {"org_id": -1}), operation_id="absent") is None
    for op in ("save-a", "save-b"):
        await db.run_sync(package_jobs.capture, **arguments, actor_id=41, operation_id=op, arguments_sha256="request-hash")
        await db.commit()
    first, second = await _versions(db)
    assert first.version != second.version and first.content_sha256 == second.content_sha256
    assert _checked(first).course["published"] is False
    assert [job.operation_id for job in await _jobs(db)] == ["save-a", "save-b"]
    assert {(job.arguments_sha256, job.actor_id) for job in await _jobs(db)} == {("request-hash", 41)}


async def test_attachment_bytes_and_private_payload_remain_pinned(db, source, approved, monkeypatch):
    course, _, _ = source
    contents = [b"first attachment"]
    monkeypatch.setattr(package_assets, "_read_file", lambda relative_path: contents[0])
    course.thumbnail_image = "cover.png"
    course.published = True
    await db.commit()

    # Even an asset change at the same storage key affects the package identity.
    contents[0] = b"second attachment"
    name = course.name
    course.name = "Temporary title"
    await db.flush()
    course.name = name
    await db.commit()
    await _settle(db)
    db.sync_session.expunge_all()
    first, second = (await db.scalars(select(PackageVersion).order_by(PackageVersion.id))).all()
    assert "payload" in inspect(first).unloaded
    first, second = await _versions(db)
    assert "payload" not in first.model_dump()
    assert list(_checked(first).assets.values()) == [b"first attachment"]
    assert list(_checked(second).assets.values()) == [b"second attachment"]
    assert first.content_sha256 != second.content_sha256


async def test_inserted_courses_and_savepoint_publication(db, source, approved):
    course, _, _ = source
    database.register_package_hooks()
    # Released savepoint publication retains its origin through the root commit.
    async with db.begin_nested():
        course.published = True
    await db.commit()

    copied_uuid = _uuid("course", 100)
    fields = course.model_dump(exclude={"id"}) | {"course_uuid": copied_uuid, "name": "Imported course"}
    db.add(PackageClassification(org_id=course.org_id, course_uuid=copied_uuid))
    result = await db.execute(insert(Course).values(**fields).returning(Course.course_uuid))
    assert result.scalar_one() == copied_uuid
    await db.commit()
    first, second = await _versions(db)
    assert first.origin == second.origin == "publish"
    assert (first.course_uuid, second.course_uuid) == (course.course_uuid, copied_uuid)
    assert _checked(second).course["name"] == "Imported course"


def test_capture_runs_in_a_synchronous_session(clock):
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.connection.executescript(_sqlite_schema_script())
        with Session(engine) as session:
            org = Organization(
                id=1, org_uuid="org_training", name="Training",
                slug="training", email="training@example.test", **STAMP,
            )
            course = Course(
                id=1, org_id=1, course_uuid=_uuid("course", 1),
                name="Offline draft", public=False, open_to_contributors=False, **STAMP,
            )
            session.add_all([org, course])
            session.commit()
            version = package_jobs.capture(
                session, org_id=1, course_id=1, origin="manual", now=clock.now,
                actor_id=1, operation_id="offline-save",
            )
            assert version is not None
            assert version.status == "unsaved" and version.reason == "destination_missing"
            assert _checked(version).course["name"] == "Offline draft"
            session.commit()
    finally:
        engine.dispose()


async def test_recovered_history_is_ordered_and_deduplicated_by_save_time(
    db, source, approved, clock, org, admin_user,
):
    course, _, _ = source
    course.published = True
    await db.commit()
    course.name = "Older version recovered later"
    await db.commit()
    await _settle(db)
    newest, older = await _versions(db)
    older.created_at = clock.now - 30
    older.origin = "recovered"
    await db.commit()

    async def history(**kwargs):
        result = await package_jobs.read_packages(db, org.id, admin_user.id, **kwargs)
        return [v["version"] for v in result["versions"]]

    assert await history() == [newest.version, older.version]
    assert await history(before=newest.id) == [older.version]
    assert await history(before=older.id) == []
    with pytest.raises(HTTPException, match="not_found"):
        await history(before=older.id + 500)
    # Reverting the latest version to the old content must still trigger a new save.
    clock.now += 5
    course.name = newest.course_name
    await db.commit()
    await _settle(db)
    assert len(await _versions(db)) == 2
    course.name = older.course_name
    await db.commit()
    await _settle(db)
    saved = await _versions(db)
    assert len(saved) == 3 and saved[-1].content_sha256 == older.content_sha256
    saved[-1].created_at = newest.created_at
    await db.commit()
    assert await history(before=saved[-1].id) == [newest.version, older.version]


async def test_multi_row_insert_detects_each_published_course(db, source, approved):
    course, _, _ = source
    records = []
    for index in (110, 111):
        uid = _uuid("course", index)
        db.add(PackageClassification(org_id=course.org_id, course_uuid=uid))
        records.append(course.model_dump(exclude={"id"}) | {
            "course_uuid": uid, "name": f"Imported course {index}", "published": True,
        })
    result = await db.execute(insert(Course).values(records).returning(Course.course_uuid))
    assert set(result.scalars()) == {row["course_uuid"] for row in records}
    await db.commit()
    assert sorted(_checked(v).course["name"] for v in await _versions(db)) == [
        "Imported course 110", "Imported course 111",
    ]


async def test_quiet_period_defers_all_asset_io_and_a_missing_attachment_fails_closed(
    db, source, approved, clock, monkeypatch,
):
    course, _, activity = source
    reads = []
    asset = b"image" * 400_000

    def read(key):
        reads.append(key)
        return asset

    monkeypatch.setattr(package_assets, "_read_file", read)
    course.thumbnail_image, course.published = "image.png", True
    await db.commit()
    reads.clear()

    async def edit(text):
        clock.now += 10
        activity.content = _page(text)
        database.note_package_edit(db.sync_session, activity.course_id, origin="collab")
        await db.commit()

    async def finish():
        clock.now += 300
        assert await db.run_sync(package_jobs.finalize_candidates, now=clock.now) == 1
        await db.commit()

    for index in range(5):
        await edit(f"edit {index}")
    assert not reads
    assert len((await _versions(db))[-1].payload) < 20_000
    await finish()
    assert len(reads) == 2 and len(await _jobs(db)) == 2
    await edit("another edit")
    await edit("edit 4")
    await finish()
    assert len(await _versions(db)) == 2
    await edit("not available")
    monkeypatch.setattr(package_assets, "_read_file", lambda _: (_ for _ in ()).throw(TimeoutError()))
    await finish()
    last = (await _versions(db))[-1]
    assert last.status == "unsaved" and last.reason == "snapshot_unavailable" and last.payload is None


async def test_unsupported_media_is_explained_without_exposing_content(db, source, approved):
    course, _, activity = source
    course.published = True
    activity.content = _doc({"type": "blockH5P", "attrs": {"h5pUrl": "https://example.invalid/private"}})
    await db.commit()
    version, = await _versions(db)
    assert version.reason == "unsupported_asset" and version.payload is None
