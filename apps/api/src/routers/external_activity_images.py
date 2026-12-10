from typing import Literal

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.activities import Activity
from src.db.users import AnonymousUser, PublicUser
from src.security.auth import get_current_user
from src.services.courses.activities.access import verify_activity_reader_access_by_uuid
from src.services.media.outline_images import (
    CACHE_CONTROL, get_activity_image, get_outline_images, is_image_identifier,
)

router = APIRouter()
_HEADERS = {"Cache-Control": CACHE_CONTROL}


class ImagePreviewRequest(BaseModel):
    attachments: list[str] = Field(min_length=1, max_length=32)
    width: Literal[640, 1200]


async def _authorize_images(
    request: Request, course_uuid: str, activity_uuid: str, attachments: list[str], db: AsyncSession,
) -> Activity:
    if (not is_image_identifier(course_uuid, "course_")
            or not is_image_identifier(activity_uuid, "activity_")
            or not all(is_image_identifier(value) for value in attachments)):
        raise HTTPException(404, "Image not found", headers=_HEADERS)
    try:
        user = await get_current_user(request, db)
        if not isinstance(user, (AnonymousUser, PublicUser)):
            raise HTTPException(403, "Image access denied")
        activity, _ = await verify_activity_reader_access_by_uuid(
            request, activity_uuid, user, db, course_uuid=course_uuid,
        )
        return activity
    except HTTPException as error:
        raise HTTPException(error.status_code, error.detail, headers={**(error.headers or {}), **_HEADERS}) from None


@router.post("/courses/{course_uuid}/activities/{activity_uuid}/outline-images")
async def preview_outline_images(
    request: Request,
    course_uuid: str,
    activity_uuid: str,
    batch: ImagePreviewRequest,
    db: AsyncSession = Depends(get_db_session),
):
    activity = await _authorize_images(request, course_uuid, activity_uuid, batch.attachments, db)
    storage = get_outline_images()
    if storage is None:
        raise HTTPException(404, "Image not found", headers=_HEADERS)
    try:
        images = {
            attachment_id: storage.sign(image, preview_width=batch.width)
            for attachment_id in dict.fromkeys(batch.attachments)
            if (image := get_activity_image(activity.extra_metadata, attachment_id)) is not None
        }
    except (BotoCoreError, ClientError, ValueError):
        raise HTTPException(503, "Image temporarily unavailable", headers=_HEADERS) from None
    return JSONResponse({"images": images}, headers=_HEADERS)


@router.get("/courses/{course_uuid}/activities/{activity_uuid}/outline-images/{attachment_id}")
async def redirect_outline_image(
    request: Request,
    course_uuid: str,
    activity_uuid: str,
    attachment_id: str,
    db: AsyncSession = Depends(get_db_session),
):
    activity = await _authorize_images(request, course_uuid, activity_uuid, [attachment_id], db)
    storage = get_outline_images()
    image = get_activity_image(activity.extra_metadata, attachment_id)
    if storage is None or image is None:
        raise HTTPException(404, "Image not found", headers=_HEADERS)
    try:
        url = storage.sign(image)
    except (BotoCoreError, ClientError, ValueError):
        raise HTTPException(503, "Image temporarily unavailable", headers=_HEADERS) from None
    return RedirectResponse(url, status_code=302, headers=_HEADERS)
