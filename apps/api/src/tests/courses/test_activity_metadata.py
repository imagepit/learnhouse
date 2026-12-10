"""Service-level tests for the Activity.extra_metadata JSONB field."""

import io
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException, Request, UploadFile
from sqlmodel import select
from starlette.datastructures import Headers

from src.db.courses.activities import (
    Activity,
    ActivityCreate,
    ActivitySubTypeEnum,
    ActivityTypeEnum,
    ActivityUpdate,
)
from src.db.users import APITokenUser
from src.services.courses.activities.activities import (
    create_activity,
    update_activity,
)
from src.services.courses.activities.pdf import create_documentpdf_activity


IMPORT_UUID = "apitoken_00000000-0000-4000-8000-000000000001"
ATTACHMENT = "00000000-0000-4000-8000-000000000002"
IMAGES = {ATTACHMENT: {
    "objectKey": f"uploads/00000000-0000-4000-8000-000000000003/{ATTACHMENT}/sample.png",
    "contentType": "image/png",
}}


@pytest.fixture
def bypass_activity_rbac():
    """Patches check_resource_access where activity services import it."""
    with patch(
        "src.services.courses.activities.activities.check_resource_access",
        new_callable=AsyncMock,
    ), patch(
        "src.services.courses.activities.pdf.check_resource_access",
        new_callable=AsyncMock,
    ):
        yield


@pytest.mark.asyncio
async def test_create_activity_with_extra_metadata(
    db, org, course, chapter, admin_user, mock_request, bypass_activity_rbac
):
    payload = ActivityCreate(
        name="a",
        chapter_id=chapter.id,
        extra_metadata={"x": 1},
    )

    created = await create_activity(mock_request, payload, admin_user, db)

    assert created.extra_metadata == {"x": 1}

    row = (await db.execute(select(Activity).where(Activity.id == created.id))).scalars().first()
    assert row is not None
    assert row.extra_metadata == {"x": 1}


async def test_outline_images_can_only_be_created_by_the_configured_import_token(
    db, org, chapter, admin_user, mock_request, bypass_activity_rbac, monkeypatch,
):
    monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMPORT_TOKEN_UUID", IMPORT_UUID)
    import_request = Request({**mock_request.scope, "headers": [(b"x-learnhouse-outline-import", b"1")]})
    trusted = APITokenUser(org_id=org.id, user_uuid=IMPORT_UUID)
    other = APITokenUser(org_id=org.id, user_uuid="apitoken_00000000-0000-4000-8000-000000000004")
    metadata = {"outline": {"images": IMAGES, "documentId": "outline-document"}, "reader_layout": "sections"}
    payload = ActivityCreate(name="new", chapter_id=chapter.id, extra_metadata=metadata)

    for principal in (admin_user, other, trusted):
        created = await create_activity(mock_request, payload, principal, db)
        assert created.extra_metadata == {"outline": {"documentId": "outline-document"}, "reader_layout": "sections"}
    for principal in (admin_user, other):
        with pytest.raises(HTTPException) as denied:
            await create_activity(import_request, payload, principal, db)
        assert denied.value.status_code == 403

    created = await create_activity(import_request, payload, trusted, db)
    assert (await db.get(Activity, created.id)).extra_metadata == metadata


async def test_outline_image_metadata_only_update_preserves_body_version_and_pipeline_fields(
    db, org, activity, admin_user, mock_request, bypass_activity_rbac, monkeypatch,
):
    monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMPORT_TOKEN_UUID", IMPORT_UUID)
    import_request = Request({**mock_request.scope, "headers": [(b"x-learnhouse-outline-import", b"1")]})
    trusted = APITokenUser(org_id=org.id, user_uuid=IMPORT_UUID)
    other = APITokenUser(org_id=org.id, user_uuid="apitoken_00000000-0000-4000-8000-000000000004")
    activity.extra_metadata = {
        "outline": {"documentId": "outline-document"},
        "reader_layout": "sections",
        "captions": {"enabled": True},
    }
    await db.commit()
    body = activity.content
    version = activity.current_version
    payload = ActivityUpdate(extra_metadata={
        **activity.extra_metadata,
        "outline": {**activity.extra_metadata["outline"], "images": IMAGES},
    })
    resource = activity.activity_uuid

    updated = await update_activity(import_request, payload, resource, trusted, db)
    assert updated.extra_metadata == payload.extra_metadata
    assert updated.content == body and updated.current_version == version

    replacement = {ATTACHMENT: {**IMAGES[ATTACHMENT],
                               "objectKey": IMAGES[ATTACHMENT]["objectKey"].replace("sample", "other")}}
    forge = ActivityUpdate(extra_metadata={"outline": {"images": replacement}})
    for principal in (admin_user, other):
        with pytest.raises(HTTPException) as denied:
            await update_activity(import_request, forge, resource, principal, db)
        assert denied.value.status_code == 403
        updated = await update_activity(mock_request, forge, resource, principal, db)
        assert updated.extra_metadata["outline"]["images"] == IMAGES
    updated = await update_activity(mock_request, ActivityUpdate(extra_metadata=None), resource, admin_user, db)
    assert updated.extra_metadata == {"outline": {"images": IMAGES}, "captions": {"enabled": True}}
    assert updated.content == body and updated.current_version == version


@pytest.mark.asyncio
async def test_update_activity_clears_extra_metadata(
    db, org, course, chapter, activity, admin_user, mock_request, bypass_activity_rbac
):
    # Start from non-None metadata so we can prove None clears it.
    activity.extra_metadata = {"prior": "value"}
    db.add(activity)
    await db.commit()
    await db.refresh(activity)
    assert activity.extra_metadata == {"prior": "value"}

    # Build via model_validate so extra_metadata=None is *set* (not default).
    update_obj = ActivityUpdate.model_validate({"extra_metadata": None})
    assert "extra_metadata" in update_obj.model_fields_set

    updated = await update_activity(
        mock_request, update_obj, activity.activity_uuid, admin_user, db
    )

    assert updated.extra_metadata is None

    await db.execute(select(Activity).where(Activity.id == activity.id))  # flush expired state
    row = (await db.execute(select(Activity).where(Activity.id == activity.id))).scalars().first()
    assert row.extra_metadata is None


@pytest.mark.asyncio
async def test_update_activity_sets_extra_metadata(
    db, org, course, chapter, activity, admin_user, mock_request, bypass_activity_rbac
):
    assert activity.extra_metadata is None

    updated = await update_activity(
        mock_request,
        ActivityUpdate(extra_metadata={"k": [1, 2, 3], "flag": True}),
        activity.activity_uuid,
        admin_user,
        db,
    )

    assert updated.extra_metadata == {"k": [1, 2, 3], "flag": True}

    row = (await db.execute(select(Activity).where(Activity.id == activity.id))).scalars().first()
    assert row.extra_metadata == {"k": [1, 2, 3], "flag": True}


@pytest.mark.asyncio
async def test_create_documentpdf_activity_passes_extra_metadata(
    db, org, course, chapter, admin_user, mock_request, bypass_activity_rbac
):
    pdf_file = UploadFile(
        filename="x.pdf",
        file=io.BytesIO(b"%PDF-1.4 stub"),
        headers=Headers({"content-type": "application/pdf"}),
    )

    with patch(
        "src.services.courses.activities.pdf.upload_pdf",
        new_callable=AsyncMock,
        return_value="x.pdf",
    ) as mock_upload, patch(
        "src.services.courses.activities.utils.track", new_callable=AsyncMock
    ) as mock_track:
        created = await create_documentpdf_activity(
            mock_request,
            name="pdf-activity",
            chapter_id=str(chapter.id),
            current_user=admin_user,
            db_session=db,
            pdf_file=pdf_file,
            extra_metadata={"source": "upload", "page_count": 3},
        )

    mock_upload.assert_awaited_once()
    mock_track.assert_awaited_once_with(
        event_name="activity_created",
        org_id=course.org_id,
        user_id=admin_user.id,
        properties={
            "course_uuid": course.course_uuid,
            "activity_uuid": created.activity_uuid,
            "activity_type": "TYPE_DOCUMENT",
        },
    )
    assert created.extra_metadata == {"source": "upload", "page_count": 3}
    assert created.activity_type == ActivityTypeEnum.TYPE_DOCUMENT
    assert created.activity_sub_type == ActivitySubTypeEnum.SUBTYPE_DOCUMENT_PDF

    row = (await db.execute(select(Activity).where(Activity.id == created.id))).scalars().first()
    assert row is not None
    assert row.extra_metadata == {"source": "upload", "page_count": 3}
