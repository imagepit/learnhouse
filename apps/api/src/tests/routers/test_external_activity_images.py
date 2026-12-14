from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.core.events.database import get_db_session
from sqlalchemy import update

from src.db.user_organizations import UserOrganization
from src.db.users import InternalUser
from src.routers import external_activity_images
from src.services.ai.tools import doc_ops
from src.services.media.outline_images import get_image_preview, get_outline_images

R2 = "https://" + "0" * 32 + ".r2.cloudflarestorage.com"
ATTACHMENT = str(uuid4())
UPLOAD_FOLDER = str(uuid4())


def image_entry(attachment_id, name, mime):
    return {"objectKey": f"uploads/{UPLOAD_FOLDER}/{attachment_id}/{name}", "contentType": mime}


async def set_images(db, activity, entries):
    activity.extra_metadata = {"outline": {"images": entries}}
    db.add(activity)
    await db.commit()


@pytest.fixture
async def images(monkeypatch, db, course, activity):
    course.course_uuid = f"course_{uuid4()}"
    activity.activity_uuid = f"activity_{uuid4()}"
    course.public = True
    course.published = True
    activity.published = True
    db.add(course)
    db.add(activity)
    await db.commit()

    row = dict(course_uuid=course.course_uuid, activity_uuid=activity.activity_uuid, attachment_id=ATTACHMENT)
    await set_images(db, activity, {ATTACHMENT: image_entry(ATTACHMENT, "sample.svg", "image/svg+xml")})
    env = {"ENDPOINT": R2, "BUCKET": "outline-originals",
           "ACCESS_KEY_ID": "fake-access-key", "SECRET_ACCESS_KEY": "fake-secret"}
    for key, value in env.items():
        monkeypatch.setenv(f"LEARNHOUSE_OUTLINE_R2_{key}", value)
    monkeypatch.delenv("LEARNHOUSE_OUTLINE_IMAGE_WORKER_ORIGIN", raising=False)
    monkeypatch.delenv("LEARNHOUSE_OUTLINE_IMAGE_PREVIEW_KEY", raising=False)
    get_outline_images.cache_clear()
    get_image_preview.cache_clear()
    app = FastAPI()
    app.include_router(external_activity_images.router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://learnhouse.test") as client:
        yield client, row
    get_outline_images.cache_clear()
    get_image_preview.cache_clear()


def image_path(row):
    return f"/api/v1/courses/{row['course_uuid']}/activities/{row['activity_uuid']}/outline-images/{row['attachment_id']}"


async def test_batch_authorizes_once_and_only_issues_urls_for_registered_images(images, monkeypatch, db, activity):
    client, row = images
    png = str(uuid4())
    missing = str(uuid4())
    await set_images(db, activity, {
        ATTACHMENT: image_entry(ATTACHMENT, "sample.svg", "image/svg+xml"),
        png: image_entry(png, "sample.png", "image/png"),
        missing: image_entry(png, "wrong-attachment.png", "image/png"),
    })
    monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMAGE_WORKER_ORIGIN", "https://preview.example.org")
    monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMAGE_PREVIEW_KEY", "00" * 32)
    verifier = AsyncMock(wraps=external_activity_images.verify_activity_reader_access_by_uuid)
    monkeypatch.setattr(external_activity_images, "verify_activity_reader_access_by_uuid", verifier)
    batch_path = image_path(row).rsplit("/", 1)[0]
    response = await client.post(batch_path, json={"attachments": [png, ATTACHMENT, png, missing], "width": 640})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    verifier.assert_awaited_once()
    urls = response.json()["images"]
    assert set(urls) == {png, ATTACHMENT}
    assert urls[png].startswith("https://preview.example.org/preview/")
    assert "sample.png" not in urls[png]
    assert parse_qs(urlsplit(urls[ATTACHMENT]).query)["response-content-disposition"] == ["attachment"]
    original = await client.get(batch_path + "/" + png)
    assert original.headers["location"].startswith(R2 + "/")


async def test_batch_denies_revoked_users_and_cross_course_references(images, db, course):
    client, row = images
    params = {"attachments": [ATTACHMENT], "width": 1200}
    wrong = image_path({**row, "course_uuid": f"course_{uuid4()}"}).rsplit("/", 1)[0]
    assert (await client.post(wrong, json=params)).status_code == 404
    batch_path = image_path(row).rsplit("/", 1)[0]
    assert (await client.post(batch_path, json={**params, "width": 100})).status_code == 422
    assert (await client.post(batch_path, json={**params, "attachments": [ATTACHMENT] * 33})).status_code == 422
    course.public = False
    db.add(course)
    await db.commit()
    denied = await client.post(batch_path, json=params)
    assert denied.status_code == 401
    assert denied.headers["cache-control"] == "private, no-store"
    assert "images" not in denied.json()


async def test_public_redirect_uses_dedicated_bucket_and_signed_response_controls(images):
    client, row = images
    response = await client.get(image_path(row))
    assert response.status_code == 302, response.text
    assert response.headers["cache-control"] == "private, no-store"
    url = urlsplit(response.headers["location"])
    assert f"{url.scheme}://{url.netloc}" == R2
    assert url.path == f"/outline-originals/uploads/{UPLOAD_FOLDER}/{ATTACHMENT}/sample.svg"
    query = parse_qs(url.query)
    assert query["X-Amz-Expires"] == ["60"]
    assert query["response-cache-control"] == ["private, no-store"]
    assert query["response-content-type"] == ["image/svg+xml"]
    assert query["response-content-disposition"] == ["attachment"]
    assert query["X-Amz-Credential"][0].startswith("fake-access-key/")
    assert "fake-secret" not in response.headers["location"]


@pytest.mark.parametrize("mime", ["image/png", "image/jpeg", "image/gif", "image/webp"])
async def test_extensionless_raster_uses_signed_original_even_when_preview_is_enabled(images, monkeypatch, mime, db, activity):
    client, row = images
    await set_images(db, activity, {ATTACHMENT: image_entry(ATTACHMENT, "image", mime)})
    monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMAGE_WORKER_ORIGIN", "https://preview.example.org")
    monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMAGE_PREVIEW_KEY", "00" * 32)

    path = image_path(row)
    original = await client.get(path)
    assert original.status_code == 302
    batch = await client.post(path.rsplit("/", 1)[0], json={"attachments": [ATTACHMENT], "width": 640})
    assert batch.status_code == 200
    for url in (original.headers["location"], batch.json()["images"][ATTACHMENT]):
        parsed = urlsplit(url)
        assert f"{parsed.scheme}://{parsed.netloc}" == R2
        assert parsed.path == f"/outline-originals/uploads/{UPLOAD_FOLDER}/{ATTACHMENT}/image"
        assert parse_qs(parsed.query)["response-content-type"] == [mime]


async def test_metadata_changes_take_effect_without_restarting_signer(images, db, activity):
    client, row = images
    path = image_path(row)
    assert (await client.get(path)).status_code == 302

    await set_images(db, activity, {ATTACHMENT: image_entry(ATTACHMENT, "replaced.png", "image/png")})
    updated = await client.get(path)
    assert updated.status_code == 302
    assert urlsplit(updated.headers["location"]).path.endswith("/replaced.png")

    await set_images(db, activity, {})
    assert (await client.get(path)).status_code == 404


async def test_same_course_cannot_use_another_activity_image(images, db, activity):
    client, row = images
    other = type(activity).model_validate(activity, update={
        "id": None, "activity_uuid": f"activity_{uuid4()}", "extra_metadata": None,
    })
    db.add(other)
    await db.commit()
    path = image_path({**row, "activity_uuid": other.activity_uuid})
    assert (await client.get(path)).status_code == 404
    batch = await client.post(path.rsplit("/", 1)[0], json={"attachments": [ATTACHMENT], "width": 640})
    assert batch.status_code == 200
    assert batch.json() == {"images": {}}


async def test_revoking_public_access_or_substituting_ids_never_redirects(images, db, course):
    client, row = images
    for wrong, identify in [
        ("attachment_id", str(uuid4())),
        ("activity_uuid", f"activity_{uuid4()}"),
        ("course_uuid", f"course_{uuid4()}"),
    ]:
        response = await client.get(image_path({**row, wrong: identify}))
        assert response.status_code == 404
        assert "location" not in response.headers
    course.public = False
    db.add(course)
    await db.commit()
    response = await client.get(image_path(row))
    assert response.status_code == 401
    assert response.headers["cache-control"] == "private, no-store"
    assert "location" not in response.headers


@pytest.mark.parametrize(("field", "value"), [
    ("course_uuid", "course_invalid"),
    ("activity_uuid", "activity_invalid"),
    ("attachment_id", "invalid"),
])
async def test_malformed_image_identifiers_are_rejected_before_authentication(images, monkeypatch, field, value):
    client, row = images
    current_user = AsyncMock()
    monkeypatch.setattr(external_activity_images, "get_current_user", current_user)

    response = await client.get(image_path({**row, field: value}))

    assert response.status_code == 404
    assert response.json() == {"detail": "Image not found"}
    assert response.headers["cache-control"] == "private, no-store"
    current_user.assert_not_awaited()


async def test_non_reader_identity_cannot_request_images(images, monkeypatch):
    client, row = images
    monkeypatch.setattr(external_activity_images, "get_current_user", AsyncMock(return_value=InternalUser()))

    response = await client.get(image_path(row))

    assert response.status_code == 403
    assert response.json() == {"detail": "Image access denied"}
    assert response.headers["cache-control"] == "private, no-store"
    assert "location" not in response.headers


async def test_private_course_denies_other_org_and_accepts_admin(images, db, course, monkeypatch, admin_user, regular_user, other_org):
    client, row = images
    course.public = False
    db.add(course)
    await db.commit()

    await db.execute(update(UserOrganization).where(UserOrganization.user_id == regular_user.id).values(org_id=other_org.id))
    await db.commit()

    async def cookie_user(request, _db):
        return admin_user if request.cookies.get("LH_access") else regular_user

    monkeypatch.setattr(external_activity_images, "get_current_user", cookie_user)
    response = await client.get(image_path(row))
    assert response.status_code == 403
    assert "location" not in response.headers
    client.cookies.set("LH_access", "test-session")
    response = await client.get(image_path(row))
    assert response.status_code == 302, response.text


@pytest.mark.parametrize("entry", [
    None,
    {"objectKey": 5, "contentType": "image/png"},
    {"objectKey": f"uploads/folder/{ATTACHMENT}/sample.png", "contentType": "image/png"},
    {"objectKey": "uploads/sample.png", "contentType": "image/png"},
    image_entry(str(uuid4()), "sample.png", "image/png"),
    image_entry(ATTACHMENT, "../sample.png", "image/png"),
    image_entry(ATTACHMENT, "sample.svg", "image/png"),
    image_entry(ATTACHMENT, "sample.bin", "image/png"),
    image_entry(ATTACHMENT, "sample", "image/svg+xml"),
])
async def test_invalid_metadata_entry_does_not_sign(images, db, activity, entry):
    client, row = images
    await set_images(db, activity, {ATTACHMENT: entry})
    response = await client.get(image_path(row))
    assert response.status_code == 404
    assert "location" not in response.headers


async def test_without_credentials_does_not_sign(images, monkeypatch):
    client, row = images
    monkeypatch.delenv("LEARNHOUSE_OUTLINE_R2_SECRET_ACCESS_KEY")

    path = image_path(row)
    original = await client.get(path)
    batch = await client.post(path.rsplit("/", 1)[0], json={"attachments": [ATTACHMENT], "width": 640})

    for response in (original, batch):
        assert response.status_code == 404
        assert response.json() == {"detail": "Image not found"}
        assert response.headers["cache-control"] == "private, no-store"
        assert "location" not in response.headers


async def test_invalid_r2_endpoint_disables_storage(images, monkeypatch, caplog):
    client, row = images
    monkeypatch.setenv("LEARNHOUSE_OUTLINE_R2_ENDPOINT", "https://storage.example.org")

    response = await client.get(image_path(row))

    assert response.status_code == 404
    assert "location" not in response.headers
    assert "Outline image delivery disabled: invalid configuration" in caplog.messages


async def test_unexpected_signing_destination_returns_a_private_503(images, monkeypatch):
    client, row = images
    storage = get_outline_images()
    monkeypatch.setattr(
        storage.client, "generate_presigned_url",
        lambda *args, **kwargs: "https://storage.example.org/outline-originals/image?signature=test",
    )

    path = image_path(row)
    original = await client.get(path)
    batch = await client.post(path.rsplit("/", 1)[0], json={"attachments": [ATTACHMENT], "width": 640})

    for response in (original, batch):
        assert response.status_code == 503
        assert response.json() == {"detail": "Image temporarily unavailable"}
        assert response.headers["cache-control"] == "private, no-store"
        assert "location" not in response.headers


@pytest.mark.parametrize("preview_key", [None, "invalid"], ids=["unconfigured", "invalid-key"])
async def test_unavailable_preview_signs_original_png(images, db, activity, monkeypatch, caplog, preview_key):
    client, row = images
    await set_images(db, activity, {ATTACHMENT: image_entry(ATTACHMENT, "sample.png", "image/png")})
    if preview_key is not None:
        monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMAGE_WORKER_ORIGIN", "https://preview.example.org")
        monkeypatch.setenv("LEARNHOUSE_OUTLINE_IMAGE_PREVIEW_KEY", preview_key)

    response = await client.post(
        image_path(row).rsplit("/", 1)[0], json={"attachments": [ATTACHMENT], "width": 1200},
    )

    assert response.status_code == 200
    parsed = urlsplit(response.json()["images"][ATTACHMENT])
    assert f"{parsed.scheme}://{parsed.netloc}" == R2
    assert parsed.path == f"/outline-originals/uploads/{UPLOAD_FOLDER}/{ATTACHMENT}/sample.png"
    assert parse_qs(parsed.query)["response-content-type"] == ["image/png"]
    if preview_key is not None:
        assert "Outline image transformation disabled: invalid configuration" in caplog.messages


def test_ai_can_validate_https_image_urls_without_granting_outline_access():
    assert not doc_ops.attrs_problems("blockImage", {"externalUrl": "https://example.org/photo.png", "alt": "Photo"})
    for url in ["http://example.org/photo.png", "https://name:pass@example.org/photo.png", "javascript:alert(1)"]:
        assert doc_ops.attrs_problems("blockImage", {"externalUrl": url})

    editor = doc_ops.Editor({"type": "doc", "content": [{"type": "blockImage", "attrs": {"outlineAttachmentId": ATTACHMENT}}]})
    editor.set_attrs([0], {"alt": "Updated description"})
    assert editor.node([0])["attrs"]["outlineAttachmentId"] == ATTACHMENT
    with pytest.raises(doc_ops.DocError):
        editor.set_attrs([0], {"outlineAttachmentId": str(uuid4())})
