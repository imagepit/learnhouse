"""学習パスの章を選んだときの保存、目次、進捗、修了証。"""

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlmodel import col, select

from src.db.courses.activities import Activity, ActivityTypeEnum
from src.db.courses.assignments import AssignmentUserSubmission, AssignmentUserSubmissionStatus, AssignmentUserSubmissionUpdate
from src.db.courses.certifications import CertificateUser
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.drip import DripScheduleUpdate
from src.db.paths import Path, PathCertificate, PathCourse, PathCoursesUpdate, PathEnrollment
from src.db.trail_runs import TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.db.users import APITokenUser
from src.services.courses import chapters, drip, imagepit_completion
from src.services.courses.activities.assignments import update_assignment_submission
from src.services.paths import paths
from src.services.trail import trail
from src.tests.services.test_certification_edge_paths import _certification
from src.tests.services.test_paths_service import _count_queries, _course, _path


@pytest.fixture(autouse=True)
def no_events(monkeypatch):
    for module in (paths, trail):
        monkeypatch.setattr(module, "track", AsyncMock())
        monkeypatch.setattr(module, "dispatch_webhooks", AsyncMock())
    monkeypatch.setattr(trail, "record_audit_event", AsyncMock())


@pytest.fixture
async def lessons(db, course, activity):
    rows = [activity]
    for number in range(2, 7):
        args = dict(course_id=course.id, org_id=course.org_id, creation_date="", update_date="")
        ch = Chapter(id=number, name=f"第{number}章", chapter_uuid=f"chapter_{number}", **args)
        lesson = Activity(id=number, name=f"教材{number}", activity_uuid=f"activity_{number}",
                          activity_type=activity.activity_type, activity_sub_type=activity.activity_sub_type,
                          published=True, content={}, **args)
        db.add_all([
            ch, lesson, CourseChapter(chapter_id=number, order=number, **args),
            ChapterActivity(chapter_id=number, activity_id=number, order=1, **args),
        ])
        rows.append(lesson)
    await db.commit()
    return rows


@pytest.fixture
async def save(db, org, course, admin_user, lessons):
    read = await _path(db, org, admin_user, [(course, True)], certificate_enabled=True)

    async def change(**fields):
        payload = PathCoursesUpdate.model_validate({"courses": [{"course_uuid": course.course_uuid, **fields}]})
        return await paths.set_path_courses(None, read.path_uuid, payload, admin_user, db)

    return change


async def test_save_omission_null_and_invalid_chapters(db, save):
    for values in ([], ["chapter_2", "chapter_2"], ["chapter_other"]):
        with pytest.raises(HTTPException) as exc:
            await save(chapter_uuids=values)
        assert exc.value.status_code == 400
    assert (await save(chapter_uuids=["chapter_2"])).courses[0].chapter_uuids == ["chapter_2"]
    assert (await save(required=False)).courses[0].chapter_uuids == ["chapter_2"]
    assert (await save(chapter_uuids=None)).courses[0].chapter_uuids is None
    assert (await db.exec(select(PathCourse.id).where(col(PathCourse.chapter_uuids).is_(None)))).one()


@pytest.mark.parametrize("rule", [{"require_previous": True}, {"require_chapters": ["chapter_test"]}])
async def test_drip_conflicts_in_both_directions(db, save, course, admin_user, mock_request, rule):
    async def update():
        schedule = DripScheduleUpdate(settings={}, chapters=[{"chapter_uuid": "chapter_2", "rule": rule}])
        await drip.update_drip_schedule(mock_request, course.course_uuid, schedule, admin_user, db)

    await save(chapter_uuids=["chapter_2"])
    with pytest.raises(HTTPException) as exc:
        await update()
    assert exc.value.status_code == 400
    await save(chapter_uuids=None)
    await update()
    with pytest.raises(HTTPException) as exc:
        await save(chapter_uuids=["chapter_2"])
    assert exc.value.status_code == 400


async def test_visible_chapters_union_and_whole_course(
    db, save, mock_request, course, regular_user, admin_user, anonymous_user,
):
    async def visible(user):
        return [ch.id for ch in await chapters.get_course_chapters(mock_request, course.id, db, user, False, slim=True)]

    all_ids = list(range(1, 7))
    read = await save(chapter_uuids=["chapter_2"])
    assert await visible(regular_user) == all_ids
    for user in (regular_user, admin_user):
        await paths.enroll_in_path(None, read.path_uuid, user, db)
    assert await visible(regular_user) == [2]
    assert await visible(admin_user) == await visible(anonymous_user) == all_ids
    token = APITokenUser(org_id=course.org_id, rights={"courses": {"action_read": True}})
    assert await visible(token) == all_ids
    other = Path(org_id=course.org_id, name="別の研修", path_uuid="path_other", published=False)
    db.add(other)
    await db.flush()
    link = PathCourse(path_id=other.id, course_id=course.id, chapter_uuids=["chapter_5"])
    db.add_all([link, PathEnrollment(path_id=other.id, user_id=regular_user.id)])
    await db.commit()
    assert await visible(regular_user) == [2]
    other.published = True
    await db.commit()
    assert await visible(regular_user) == [2, 5]
    link.chapter_uuids = None
    await db.commit()
    assert await visible(regular_user) == all_ids


async def test_removed_or_moved_chapters_and_no_published_lessons(
    db, org, save, course, regular_user, mock_request, lessons,
):
    other = await _course(db, org, 2)
    read = await save(chapter_uuids=["chapter_2", "chapter_3", "chapter_5", "chapter_6"])
    await paths.enroll_in_path(None, read.path_uuid, regular_user, db)
    await db.delete(await db.get(Chapter, 2))
    (await db.get(Chapter, 3)).course_id = other.id
    lessons[4].published = False
    lessons[5].published = False
    await db.commit()
    tree = await chapters.get_course_chapters(mock_request, course.id, db, regular_user, False)
    assert [ch.id for ch in tree] == [5, 6]
    path = await db.get(Path, read.id)
    assert not await paths.check_path_completion(None, path, regular_user.id, db)
    assert not (await paths.get_path(None, read.path_uuid, regular_user, db)).progress.completed
    lessons[5].published = True
    await db.commit()
    await trail.add_activity_to_trail(mock_request, regular_user, "activity_6", db)
    read = await paths.get_path(None, read.path_uuid, regular_user, db)
    assert read.courses[0].progress == 100 and read.progress.certificate_uuid


async def test_five_chapters_issue_only_path_certificate(db, save, course, regular_user, mock_request, lessons):
    await _certification(db, course)
    read = await save(chapter_uuids=["chapter_test", "chapter_2", "chapter_3", "chapter_5", "chapter_6"])
    await paths.enroll_in_path(None, read.path_uuid, regular_user, db)
    tree = await chapters.get_course_chapters(mock_request, course.id, db, regular_user, False)
    assert [ch.id for ch in tree] == [1, 2, 3, 5, 6]
    for i in (1, 2, 3, 5, 6):
        result = await trail.add_activity_to_trail(mock_request, regular_user, lessons[i - 1].activity_uuid, db)
        assert result.runs[0].course_total_steps == 5
    read = await paths.get_path(None, read.path_uuid, regular_user, db)
    assert read.progress.certificate_uuid and read.courses[0].progress == 100
    assert not (await db.exec(select(CertificateUser))).all()
    await save(chapter_uuids=None)
    assert (await paths.get_path(None, read.path_uuid, regular_user, db)).progress.certificate_uuid


@pytest.mark.parametrize("required", [False, True])
async def test_regrade_issues_path_certificate(
    db, save, course, activity, assignment, assignment_task,
    regular_user, admin_user, mock_request, required,
):
    activity.activity_type = ActivityTypeEnum.TYPE_ASSIGNMENT
    await db.commit()
    if required:
        await imagepit_completion.set_policy(db, course, [assignment.assignment_uuid])
    db.add(AssignmentUserSubmission(
        user_id=regular_user.id, assignment_id=assignment.id, grade=10,
        submission_status=AssignmentUserSubmissionStatus.GRADED, assignmentusersubmission_uuid="aus_test",
        creation_date="", update_date="",
    ))
    await db.commit()
    read = await save(chapter_uuids=["chapter_test"])
    await paths.enroll_in_path(None, read.path_uuid, regular_user, db)
    await trail.add_activity_to_trail(mock_request, regular_user, "activity_2", db)
    run = (await db.exec(select(TrailRun))).one()
    db.add(TrailStep(trailrun_id=run.id, trail_id=run.trail_id, user_id=regular_user.id, course_id=course.id,
                     org_id=course.org_id, activity_id=activity.id, complete=True, teacher_verified=False,
                     grade="", creation_date="", update_date=""))
    await db.commit()
    view = await trail.get_user_trail_with_orgid(mock_request, regular_user, course.org_id, db)
    assert view.runs[0].completion is None and view.runs[0].course_total_steps == 1
    assert [step.activity_id for step in view.runs[0].steps] == [activity.id]
    admin = await trail._build_trail_read(await db.get(Trail, run.trail_id), [run], db)
    assert admin.runs[0].course_total_steps == 6 and len(admin.runs[0].steps) == 2
    assert bool(admin.runs[0].completion) == required

    async def grade(value):
        await update_assignment_submission(mock_request, regular_user.id, assignment.assignment_uuid,
                                           AssignmentUserSubmissionUpdate(grade=value), admin_user, db)
        return await paths.get_path(None, read.path_uuid, regular_user, db)

    failed = await grade(20)
    assert failed.courses[0].progress == 100 and not failed.progress.completed
    assert not (await db.exec(select(PathCertificate))).all()
    passed = await grade(100)
    assert passed.progress.completed and passed.progress.certificate_uuid


async def test_mixed_path_ignores_excluded_required_assignment(
    db, org, save, course, activity, assignment, assignment_task, regular_user, admin_user, mock_request,
):
    activity.activity_type = ActivityTypeEnum.TYPE_ASSIGNMENT
    await db.commit()
    await imagepit_completion.set_policy(db, course, [assignment.assignment_uuid])
    other = await _course(db, org, 3)
    read = await save(chapter_uuids=["chapter_2"])
    payload = PathCoursesUpdate.model_validate({"courses": [
        {"course_uuid": course.course_uuid}, {"course_uuid": other.course_uuid},
    ]})
    await paths.set_path_courses(None, read.path_uuid, payload, admin_user, db)
    await paths.enroll_in_path(None, read.path_uuid, regular_user, db)
    await trail.add_activity_to_trail(mock_request, regular_user, "activity_2", db)
    assert not (await db.exec(select(PathCertificate))).all()
    await trail.add_activity_to_trail(mock_request, regular_user, "activity_p3", db)
    view = await paths.get_path(None, read.path_uuid, regular_user, db)
    assert view.progress.courses_done == 2 and not view.progress.certificate_revoked
    cert = await paths.get_path_certificate(None, view.progress.certificate_uuid, db)
    assert len(cert["path"]["courses"]) == 2


async def test_listing_keeps_each_selection_in_one_batch(
    db, org, save, course, admin_user, regular_user, mock_request, activity, assignment, assignment_task,
):
    activity.activity_type = ActivityTypeEnum.TYPE_ASSIGNMENT
    await db.commit()
    await imagepit_completion.set_policy(db, course, [assignment.assignment_uuid])
    first = await save(chapter_uuids=["chapter_2"])
    await paths.enroll_in_path(None, first.path_uuid, regular_user, db)
    await trail.add_activity_to_trail(mock_request, regular_user, "activity_2", db)
    whole = await _path(db, org, admin_user, [(course, True)], name="全章")
    counts = []
    for i, uuid in enumerate(["chapter_test", "chapter_2", "chapter_3"]):
        read = await _path(db, org, admin_user, [(course, True)], name=f"研修{i}")
        payload = PathCoursesUpdate.model_validate({"courses": [
            {"course_uuid": course.course_uuid, "chapter_uuids": [uuid]},
        ]})
        await paths.set_path_courses(None, read.path_uuid, payload, admin_user, db)
        statements, stop = _count_queries(db)
        try:
            listed = await paths.list_org_paths(None, org.id, regular_user, db)
            counts.append(len(statements))
        finally:
            stop()
        for item in listed:
            detail = await paths.get_path(None, item.path_uuid, regular_user, db)
            assert item.progress == detail.progress
    assert max(counts) == counts[0]
    by_id = {item.id: item.progress for item in listed}
    assert by_id[first.id].certificate_uuid and not by_id[whole.id].completed
    assert {item.name for item in listed if item.progress.completed} == {first.name, "研修1"}
