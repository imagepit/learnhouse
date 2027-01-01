"""IMAGEPIT: a learning path's introduction video (MP4) and its Japanese captions.

The files are readable only by people who can read the path, unlike the path
thumbnail, which is public. The path row names the current files; any other
file in the directory is never served.
"""

import asyncio
import io
import logging
from datetime import datetime
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.organizations import Organization
from src.db.paths import Path, PathRead
from src.services.courses.transfer.storage_utils import delete_storage_directory, delete_storage_file
from src.services.paths.paths import _get_path, _path_to_read, _require_manage, _require_view
from src.services.utils.upload_content import upload_content, upload_file

logger = logging.getLogger(__name__)

INTRO_VIDEO_DIR = "intro_video"
# Same ceiling as a course introduction video, and as the proxy in front of the site.
MAX_VIDEO_BYTES = 100_000_000
MAX_CAPTIONS_BYTES = 1_000_000


def _require_mp4(file: UploadFile) -> None:
    """upload_file's "video" type also takes WebM, whatever the extension says."""
    header = file.file.read(12)
    file.file.seek(0)
    if not (file.filename or "").lower().endswith(".mp4") or header[4:8] != b"ftyp":
        raise HTTPException(status_code=415, detail="The introduction video must be an MP4 file")


def _read_captions(file: UploadFile) -> bytes:
    content = file.file.read(MAX_CAPTIONS_BYTES + 1)
    if len(content) > MAX_CAPTIONS_BYTES:
        raise HTTPException(status_code=413, detail="The captions file is too large")
    try:
        lines = content.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        lines = []
    header = lines[0] if lines else ""
    valid = header == "WEBVTT" or header.startswith(("WEBVTT ", "WEBVTT\t"))
    if not (file.filename or "").lower().endswith(".vtt") or not valid:
        raise HTTPException(status_code=415, detail="The captions must be a UTF-8 WebVTT (.vtt) file")
    return content


async def _org_uuid(db_session: AsyncSession, org_id: int) -> str:
    return (
        await db_session.execute(select(Organization.org_uuid).where(Organization.id == org_id))
    ).scalar_one()


def _path_directory(org_uuid: str, path_uuid: str) -> str:
    return f"content/orgs/{org_uuid}/paths/{path_uuid}/{INTRO_VIDEO_DIR}"


async def _delete_files(org_uuid: str, path_uuid: str, names: list[str | None]) -> None:
    for name in names:
        if name:
            await asyncio.to_thread(delete_storage_file, f"{_path_directory(org_uuid, path_uuid)}/{name}")


async def _save(db_session: AsyncSession, path_uuid: str, **fields: str) -> tuple[Path, list[str | None]]:
    """Set the file names under a row lock, so of two uploads at once the later
    one sees, and cleans up, the files of the earlier one. Returns the path and
    the names that were replaced."""
    path = (
        await db_session.execute(
            select(Path).where(Path.path_uuid == path_uuid).with_for_update().execution_options(populate_existing=True)
        )
    ).scalars().first()
    if not path:  # Deleted while the file was uploading.
        raise HTTPException(status_code=404, detail="Path not found")
    if "intro_video" not in fields and not path.intro_video:
        raise HTTPException(status_code=409, detail="Add an introduction video before its captions")
    replaced = [getattr(path, key) for key in fields]
    for key, value in fields.items():
        setattr(path, key, value)
    path.update_date = str(datetime.now())
    db_session.add(path)
    await db_session.commit()
    return path, replaced


async def set_path_intro_video(
    path_uuid: str,
    video: UploadFile | None,
    captions: UploadFile | None,
    current_user,
    db_session: AsyncSession,
) -> PathRead:
    """Register or replace the video. Captions belong to one video: a new video
    without captions drops the old ones; captions alone keep the video."""
    path = await _get_path(db_session, path_uuid)
    await _require_manage(current_user, path.org_id, db_session, "action_update")
    if not video and not captions:
        raise HTTPException(status_code=400, detail="No file provided")
    if not video and not path.intro_video:
        raise HTTPException(status_code=409, detail="Add an introduction video before its captions")
    if video:
        _require_mp4(video)
    captions_content = _read_captions(captions) if captions else None

    org_uuid = await _org_uuid(db_session, path.org_id)
    directory = f"paths/{path.path_uuid}/{INTRO_VIDEO_DIR}"
    fields: dict[str, str] = {}
    try:
        if video:
            fields["intro_video"] = await upload_file(
                file=video,
                directory=directory,
                type_of_dir="orgs",
                uuid=org_uuid,
                allowed_types=["video"],
                filename_prefix="intro",
                max_size=MAX_VIDEO_BYTES,
            )
            fields["intro_video_captions"] = ""
        if captions_content is not None:
            name = f"{uuid4()}_captions.vtt"
            await upload_content(directory, "orgs", org_uuid, io.BytesIO(captions_content), name, ["vtt"])
            fields["intro_video_captions"] = name
        path, replaced = await _save(db_session, path_uuid, **fields)
    except Exception:
        await _delete_files(org_uuid, path_uuid, list(fields.values()))
        raise
    await _delete_files(org_uuid, path_uuid, replaced)
    await db_session.refresh(path)
    return await _path_to_read(db_session, path, current_user, can_manage=True)


async def remove_path_intro_video(
    path_uuid: str, current_user, db_session: AsyncSession, captions_only: bool = False
) -> PathRead:
    path = await _get_path(db_session, path_uuid)
    await _require_manage(current_user, path.org_id, db_session, "action_update")
    org_uuid = await _org_uuid(db_session, path.org_id)
    if not path.intro_video:
        return await _path_to_read(db_session, path, current_user, can_manage=True)
    fields = {"intro_video_captions": ""}
    if not captions_only:
        fields["intro_video"] = ""
    path, replaced = await _save(db_session, path_uuid, **fields)
    await _delete_files(org_uuid, path_uuid, replaced)
    await db_session.refresh(path)
    return await _path_to_read(db_session, path, current_user, can_manage=True)


async def delete_path_intro_files(org_id: int, path_uuid: str, db_session: AsyncSession) -> None:
    """Clean up after the path itself is deleted."""
    org_uuid = await _org_uuid(db_session, org_id)
    await asyncio.to_thread(delete_storage_directory, _path_directory(org_uuid, path_uuid))


def is_path_private_file(parts: list[str]) -> bool:
    """True for everything stored under a path except its public thumbnail."""
    return len(parts) >= 5 and parts[0] == "orgs" and parts[2] == "paths" and parts[4] != "thumbnails"


async def enforce_path_file_access(parts: list[str], current_user, db_session: AsyncSession) -> None:
    """404 unless the file is a current introduction file of a path in this org
    that the caller may read."""
    not_found = HTTPException(status_code=404, detail="File not found")
    if len(parts) != 6 or parts[4] != INTRO_VIDEO_DIR:
        raise not_found
    path = (
        await db_session.execute(
            select(Path)
            .join(Organization, Organization.id == Path.org_id)  # type: ignore[arg-type]
            .where(Path.path_uuid == parts[3], Organization.org_uuid == parts[1])
        )
    ).scalars().first()
    if not path:
        raise not_found
    await _require_view(path, current_user, db_session)
    if parts[5] not in (path.intro_video, path.intro_video_captions):
        raise not_found
