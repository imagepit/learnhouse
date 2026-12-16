from fastapi import HTTPException
import pytest
from sqlalchemy import text
from sqlmodel import select

from src.db.courses.activities import ActivityTypeEnum
from src.db.courses.assignments import AssignmentUserSubmission, AssignmentUserSubmissionStatus, GradingTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.db.users import PublicUser
from src.security.rbac import AccessAction, check_resource_access
from src.services.courses.course_gradebook import get_course_gradebook, read_course_gradebook
from src.services.courses.imagepit_completion import set_policy


async def enroll_learner(db, course, learner, status=StatusEnum.STATUS_IN_PROGRESS):
    trail = Trail(org_id=course.org_id, user_id=learner.id)
    db.add(trail)
    await db.flush()
    db.add(TrailRun(
        trail_id=trail.id, course_id=course.id, org_id=course.org_id,
        user_id=learner.id, status=status, creation_date="", update_date="",
    ))


async def test_gradebook_only_includes_enrolled_members_and_preserves_zero(
    db, course, assignment, assignment_task, regular_user, user_submission
):
    gradebook = await read_course_gradebook(course, db)
    assert gradebook.assignments[0].max_grade == 100
    assert gradebook.learners == []

    await enroll_learner(db, course, regular_user)
    user_submission.grade = 0
    await db.commit()

    gradebook = await read_course_gradebook(course, db)
    assert [learner.user_id for learner in gradebook.learners] == [regular_user.id]
    pending = gradebook.learners[0].results[0]
    assert pending.status == AssignmentUserSubmissionStatus.SUBMITTED
    assert pending.display_grade is None
    assert gradebook.completion_policy.required_assignment_uuids == []
    assert gradebook.completion_policy.locked
    assert gradebook.learners[0].completion is None

    user_submission.submission_status = AssignmentUserSubmissionStatus.GRADED
    await db.commit()
    gradebook = await read_course_gradebook(course, db)
    assert gradebook.learners[0].results[0].display_grade == "0/100"

    assignment.grading_type = GradingTypeEnum.PASS_FAIL
    await db.commit()
    gradebook = await read_course_gradebook(course, db)
    assert gradebook.learners[0].results[0].display_grade == "Fail (0/100)"


async def test_gradebook_completion_policy_and_current_attempt(
    db, course, activity, assignment, assignment_task, regular_user,
):
    activity.activity_type = ActivityTypeEnum.TYPE_ASSIGNMENT
    await db.commit()
    gradebook = await read_course_gradebook(course, db)
    assert gradebook.learners == []
    assert gradebook.completion_policy.model_dump() == {
        "required_assignment_uuids": [],
        "eligible_assignment_uuids": [assignment.assignment_uuid],
        "locked": False,
    }
    policy = await set_policy(db, course, [assignment.assignment_uuid])
    gradebook = await read_course_gradebook(course, db)
    assert gradebook.learners == []
    assert gradebook.completion_policy == policy

    await enroll_learner(db, course, regular_user)
    await db.flush()
    run = (await db.exec(select(TrailRun).where(TrailRun.user_id == regular_user.id))).one()
    db.add(TrailStep(
        complete=True, teacher_verified=False, grade="", trailrun_id=run.id,
        trail_id=run.trail_id, activity_id=activity.id, course_id=course.id,
        org_id=course.org_id, user_id=regular_user.id, creation_date="", update_date="",
    ))
    # A previously passed attempt cannot satisfy the requirement after a retry.
    await db.execute(text(
        "CREATE TEMP TABLE assignmentusersubmission AS SELECT * FROM main.assignmentusersubmission"
    ))
    previous = AssignmentUserSubmission(
        user_id=regular_user.id, assignment_id=assignment.id, grade=80, attempt_number=1,
        submission_status=AssignmentUserSubmissionStatus.GRADED,
        assignmentusersubmission_uuid="aus_previous", creation_date="", update_date="",
    )
    current = AssignmentUserSubmission.model_validate(previous, update={
        "id": 2, "attempt_number": 2, "grade": 0, "assignmentusersubmission_uuid": "aus_current",
    })
    previous.id = 1
    db.add_all([previous, current])
    for status, points, expected_grade, reasons in (
        (AssignmentUserSubmissionStatus.PENDING, 0, None, ["retrying"]),
        (AssignmentUserSubmissionStatus.SUBMITTED, 0, None, ["pending"]),
        (AssignmentUserSubmissionStatus.GRADED, 0, "0/100", ["failed"]),
        (AssignmentUserSubmissionStatus.GRADED, 80, "80/100", []),
    ):
        current.submission_status = status
        current.grade = points
        await db.commit()

        gradebook = await read_course_gradebook(course, db)
        assert gradebook.completion_policy.locked
        [learner] = gradebook.learners
        assert learner.completion.model_dump() == {"completed": not reasons, "reasons": reasons}
        [result] = learner.results
        assert result.status == status
        assert result.display_grade == expected_grade


async def test_gradebook_excludes_cancelled_enrollments(db, course, regular_user, admin_user):
    await enroll_learner(db, course, regular_user)
    await enroll_learner(db, course, admin_user, status=StatusEnum.STATUS_CANCELLED)
    await db.commit()

    gradebook = await read_course_gradebook(course, db)

    assert [learner.user_id for learner in gradebook.learners] == [regular_user.id]


async def test_gradebook_prefers_latest_row_of_highest_attempt_on_legacy_data(
    db, course, assignment_task, regular_user, user_submission,
):
    await enroll_learner(db, course, regular_user)
    # Shadow the current table with the pre-uniqueness schema for this SQLite connection.
    await db.execute(text(
        "CREATE TEMP TABLE assignmentusersubmission AS SELECT * FROM main.assignmentusersubmission"
    ))
    user_submission.submission_status = AssignmentUserSubmissionStatus.GRADED
    user_submission.attempt_number = 2
    for row_id, attempt, grade in ((29, 2, 50), (31, 1, 90)):
        db.add(AssignmentUserSubmission.model_validate(user_submission, update={
            "id": row_id,
            "attempt_number": attempt,
            "grade": grade,
            "assignmentusersubmission_uuid": f"aus_legacy_{row_id}",
        }))
    await db.commit()

    gradebook = await read_course_gradebook(course, db)

    assert [learner.user_id for learner in gradebook.learners] == [regular_user.id]
    assert [result.display_grade for result in gradebook.learners[0].results] == ["80/100"]


async def test_gradebook_prefers_highest_attempt_then_latest_update_for_legacy_duplicates(
    db, course, assignment, assignment_task, regular_user,
):
    trail = Trail(org_id=course.org_id, user_id=regular_user.id)
    db.add(trail)
    await db.flush()
    db.add(TrailRun(
        trail_id=trail.id, course_id=course.id, org_id=course.org_id,
        user_id=regular_user.id, creation_date="", update_date="",
    ))
    # The current table enforces uniqueness. Shadow it on this test connection
    # with the legacy layout so the gradebook executes its real database query.
    await db.execute(text(
        "CREATE TEMP TABLE assignmentusersubmission AS SELECT * FROM main.assignmentusersubmission"
    ))
    for submission_id, attempt, updated, grade in (
        (30, 3, "2026-01-10 12:00:00", 57),
        (31, 3, "2026-01-10 12:00:00", 81),
        (32, 3, "2026-01-09 12:00:00", 63),
        (33, 2, "2026-01-11 12:00:00", 92),
    ):
        db.add(AssignmentUserSubmission(
            id=submission_id, attempt_number=attempt, grade=grade,
            submission_status=AssignmentUserSubmissionStatus.GRADED,
            assignment_id=assignment.id, user_id=regular_user.id,
            assignmentusersubmission_uuid=f"aus_legacy_{submission_id}",
            creation_date="2026-01-01 12:00:00", update_date=updated,
        ))
    await db.commit()

    gradebook = await read_course_gradebook(course, db)
    [learner] = gradebook.learners
    [result] = learner.results
    assert result.assignment_uuid == assignment.assignment_uuid
    assert result.status == AssignmentUserSubmissionStatus.GRADED
    assert result.display_grade == "81/100"


async def test_course_gradebook_rejects_learner_and_allows_admin(
    db, course, regular_user, admin_user, mock_request
):
    with pytest.raises(HTTPException) as error:
        await get_course_gradebook(
            mock_request, course.course_uuid, PublicUser.model_validate(regular_user), db
        )
    assert error.value.status_code == 403

    gradebook = await get_course_gradebook(
        mock_request, course.course_uuid, PublicUser.model_validate(admin_user), db
    )
    assert gradebook.learners == []


async def test_course_gradebook_requires_a_signed_in_user(db, course, anonymous_user, mock_request):
    with pytest.raises(HTTPException) as error:
        await get_course_gradebook(mock_request, course.course_uuid, anonymous_user, db)
    assert error.value.status_code == 403
    assert error.value.detail == "Grading access required"


async def test_course_editor_without_grading_permission_cannot_read_gradebook(
    db, course, regular_user, user_role, mock_request,
):
    user_role.rights = {
        **user_role.rights,
        "courses": {**user_role.rights["courses"], "action_update": True},
    }
    await db.commit()
    decision = await check_resource_access(mock_request, db, regular_user, course.course_uuid, AccessAction.UPDATE)
    assert decision.allowed

    with pytest.raises(HTTPException) as error:
        await get_course_gradebook(mock_request, course.course_uuid, regular_user, db)
    assert error.value.status_code == 403
    assert error.value.detail == "Grading access required"


async def test_gradebook_uses_current_chapter_in_course_order(db, course, chapter, activity, assignment):
    earlier_chapter = Chapter(name="New first chapter", org_id=course.org_id, course_id=course.id)
    db.add(earlier_chapter)
    await db.flush()
    db.add(CourseChapter(
        order=0, chapter_id=earlier_chapter.id, org_id=course.org_id,
        course_id=course.id, creation_date="", update_date="",
    ))
    link = (await db.exec(
        select(ChapterActivity).where(ChapterActivity.activity_id == activity.id)
    )).one()
    link.chapter_id = earlier_chapter.id
    await db.commit()

    gradebook = await read_course_gradebook(course, db)
    assert [item.id for item in gradebook.chapters] == [earlier_chapter.id, chapter.id]
    assert assignment.chapter_id == chapter.id
    assert gradebook.assignments[0].chapter_id == earlier_chapter.id


async def test_gradebook_keeps_assignments_without_a_linked_chapter(db, course, assignment):
    course_chapter = (await db.exec(
        select(CourseChapter).where(CourseChapter.course_id == course.id)
    )).one()
    await db.delete(course_chapter)
    await db.commit()

    gradebook = await read_course_gradebook(course, db)
    assert gradebook.chapters == []
    assert gradebook.assignments[0].chapter_id is None
