"""IMAGEPIT: register, replace, remove and serve a path's introduction video."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlmodel import select

from src.core.events.database import get_db_session
from src.db.paths import Path
from src.db.users import APITokenUser, AnonymousUser
from src.routers import content_files, local_content
from src.routers.paths.paths import router as paths_router
from src.security.auth import get_current_user
from src.services.paths import imagepit_intro_video as svc

MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + b"moov" + b"0123456789" * 20
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 60
VTT = "WEBVTT\n\n00:00.000 --> 00:02.000\nようこそ\n".encode()
API = "/api/v1/paths/path_intro"


@pytest.fixture
def app(db, admin_user, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # Storage writes to ./content.
    app = FastAPI()
    app.include_router(paths_router, prefix="/api/v1/paths")
    app.include_router(local_content.router)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: admin_user
    yield app
    app.dependency_overrides.clear()


@pytest.fixture
async def client(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
async def path(db, org):
    row = Path(
        name="Path", org_id=org.id, path_uuid="path_intro", published=True, public=False,
        thumbnail_image="cover.png", creation_date="2027-01-01", update_date="2027-01-01",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def _as(app, user):
    app.dependency_overrides[get_current_user] = lambda: user


def _video(content=MP4, name="intro.mp4"):
    return {"video": (name, content, "video/mp4")}


def _captions(content=VTT, name="ja.vtt"):
    return {"captions": (name, content, "text/vtt")}


def _url(org, name):
    return f"/content/orgs/{org.org_uuid}/paths/path_intro/intro_video/{name}"


def _stored(tmp_path, org):
    directory = tmp_path / "content/orgs" / org.org_uuid / "paths/path_intro/intro_video"
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else []


async def test_register_replace_and_remove_keep_the_thumbnail(client, path, org, tmp_path):
    before = (await client.get(API)).json()
    assert before["intro_video"] is None and before["intro_video_captions"] is None

    res = await client.put(f"{API}/intro-video", files={**_video(), **_captions()})
    assert res.status_code == 200, res.text
    first = res.json()
    assert first["thumbnail_image"] == "cover.png"
    assert first["intro_video"].endswith(".mp4") and first["intro_video_captions"].endswith(".vtt")
    assert _stored(tmp_path, org) == sorted([first["intro_video"], first["intro_video_captions"]])

    # A new video drops the captions of the old one, and the old files go.
    second = (await client.put(f"{API}/intro-video", files=_video())).json()
    assert second["intro_video"] != first["intro_video"] and not second["intro_video_captions"]
    assert _stored(tmp_path, org) == [second["intro_video"]]
    assert (await client.get(_url(org, first["intro_video"]))).status_code == 404

    # Captions alone keep the video, and can be removed alone.
    third = (await client.put(f"{API}/intro-video", files=_captions())).json()
    assert third["intro_video"] == second["intro_video"] and third["intro_video_captions"]
    assert (await client.get(_url(org, third["intro_video_captions"]))).content == VTT
    fourth = (await client.delete(f"{API}/intro-video/captions")).json()
    assert fourth["intro_video"] == second["intro_video"] and not fourth["intro_video_captions"]

    removed = (await client.delete(f"{API}/intro-video")).json()
    assert not removed["intro_video"] and removed["thumbnail_image"] == "cover.png"
    assert _stored(tmp_path, org) == []
    assert (await client.delete(f"{API}/intro-video")).status_code == 200  # Nothing left to remove.


@pytest.mark.parametrize(
    "files, status",
    [
        ({}, 400),
        (_video(WEBM, "intro.webm"), 415),
        (_video(WEBM, "intro.mp4"), 415),
        (_video(b"not a video at all", "intro.mp4"), 415),
        (_video(b"", "intro.mp4"), 415),
        ({**_video(), **_captions(b"1\n00:00 --> 00:01\nsrt", "ja.vtt")}, 415),
        ({**_video(), **_captions(b"WEBVTTX\n", "ja.vtt")}, 415),
        ({**_video(), **_captions("WEBVTT\nようこそ".encode("shift_jis"))}, 415),
        ({**_video(), **_captions(VTT, "ja.srt")}, 415),
        ({**_video(), **_captions(b"WEBVTT\n" + b" " * svc.MAX_CAPTIONS_BYTES)}, 413),
        (_captions(), 409),
    ],
)
async def test_invalid_files_are_refused_and_nothing_is_stored(client, path, org, tmp_path, files, status):
    res = await client.put(f"{API}/intro-video", files=files)
    assert res.status_code == status, res.text
    assert _stored(tmp_path, org) == []
    assert not (await client.get(API)).json()["intro_video"]


async def test_a_video_over_the_limit_keeps_the_current_one(client, path, org, tmp_path, monkeypatch):
    current = (await client.put(f"{API}/intro-video", files=_video())).json()["intro_video"]
    monkeypatch.setattr(svc, "MAX_VIDEO_BYTES", 100)
    assert (await client.put(f"{API}/intro-video", files=_video())).status_code == 413
    assert (await client.get(API)).json()["intro_video"] == current
    assert _stored(tmp_path, org) == [current]


async def test_a_failed_save_removes_the_new_file_only(client, path, org, tmp_path):
    current = (await client.put(f"{API}/intro-video", files=_video())).json()["intro_video"]
    with patch.object(svc, "_save", AsyncMock(side_effect=RuntimeError("db"))), pytest.raises(RuntimeError):
        await client.put(f"{API}/intro-video", files=_video())
    assert _stored(tmp_path, org) == [current]


async def test_only_people_who_can_edit_the_path_change_the_video(
    app, client, path, org, admin_user, regular_user, tmp_path
):
    def token(org_id, rights):
        return APITokenUser(
            id=1, org_id=org_id, rights=rights, token_name="t", created_by_user_id=admin_user.id
        )

    for user, status in [
        (regular_user, 403),
        (AnonymousUser(), 401),
        (token(org.id, {"courses": {"action_read": True}}), 403),
        (token(org.id + 1, {"courses": {"action_update": True}}), 403),
    ]:
        _as(app, user)
        assert (await client.put(f"{API}/intro-video", files=_video())).status_code == status
        assert (await client.delete(f"{API}/intro-video")).status_code == status
        assert (await client.delete(f"{API}/intro-video/captions")).status_code == status
    assert _stored(tmp_path, org) == []
    _as(app, token(org.id, {"courses": {"action_update": True}}))
    assert (await client.put(f"{API}/intro-video", files=_video())).status_code == 200


async def test_the_file_name_cannot_be_set_through_the_path_itself(client, path, org):
    body = {"intro_video": "../../other.mp4", "intro_video_captions": "x.vtt", "level": "beginner"}
    updated = (await client.put(API, json=body)).json()
    assert updated["level"] == "beginner" and updated["intro_video"] is None
    with patch("src.security.features_utils.plan_check.check_org_plan", new_callable=AsyncMock):
        created = (await client.post("/api/v1/paths/", json={"org_id": org.id, "name": "New", **body})).json()
    assert created["intro_video"] is None and created["intro_video_captions"] is None


async def test_the_video_follows_who_can_read_the_path(app, client, db, path, org, other_org, regular_user, admin_user):
    name = (await client.put(f"{API}/intro-video", files=_video())).json()["intro_video"]
    url = _url(org, name)

    async def statuses():
        result = []
        for user in (AnonymousUser(), regular_user, admin_user):
            _as(app, user)
            result.append((await client.get(url)).status_code)
            assert (await client.head(url)).status_code == result[-1]
        return result

    assert await statuses() == [404, 200, 200]  # Members only.
    path.public = True
    await db.commit()
    assert await statuses() == [200, 200, 200]
    path.published = False
    await db.commit()
    assert await statuses() == [404, 404, 200]  # Draft.

    # Another org's address, or a file the path does not name, never answers.
    assert (await client.get(url.replace(org.org_uuid, other_org.org_uuid))).status_code == 404
    assert (await client.get(_url(org, "other.mp4"))).status_code == 404


async def test_the_video_can_be_seeked_and_stays_out_of_shared_caches(client, path, org):
    name = (await client.put(f"{API}/intro-video", files=_video())).json()["intro_video"]
    res = await client.get(_url(org, name), headers={"Range": "bytes=4-11"})
    assert res.status_code == 206 and res.content == b"ftypisom"
    assert res.headers["content-type"] == "video/mp4"
    assert res.headers["cache-control"].startswith("private")


@pytest.mark.parametrize("check", [local_content._check_content_access, content_files._check_content_access])
async def test_both_storages_apply_the_same_gate_and_keep_thumbnails_public(check, db, path, org, regular_user):
    from fastapi import HTTPException

    path.intro_video = "v.mp4"
    await db.commit()
    base = f"orgs/{org.org_uuid}/paths/path_intro"
    assert await check(f"{base}/thumbnails/cover.png", AnonymousUser(), db) is True
    assert await check(f"{base}/intro_video/v.mp4", regular_user, db) is False
    for blocked in ("intro_video/v.mp4", "Intro_Video/v.mp4", "intro_video/x/v.mp4", "other/v.mp4"):
        with pytest.raises(HTTPException) as error:
            await check(f"{base}/{blocked}", AnonymousUser(), db)
        assert error.value.status_code == 404
    with pytest.raises(HTTPException):
        await check(f"orgs/{org.org_uuid}/PATHS/path_intro/intro_video/v.mp4", AnonymousUser(), db)


async def test_deleting_the_path_deletes_its_video(client, db, path, org, tmp_path):
    await client.put(f"{API}/intro-video", files=_video())
    assert (await client.delete(API)).status_code == 200
    assert _stored(tmp_path, org) == []
    assert (await db.execute(select(Path))).first() is None


def _run_before(monkeypatch, name, other_request):
    """Let another request finish just before this one writes its file."""
    store = getattr(svc, name)

    async def raced(*args, **kwargs):
        assert (await other_request()).status_code == 200
        return await store(*args, **kwargs)

    monkeypatch.setattr(svc, name, raced)


async def test_a_path_deleted_during_the_upload_leaves_no_file(client, db, path, org, tmp_path, monkeypatch):
    _run_before(monkeypatch, "upload_file", lambda: client.delete(API))
    res = await client.put(f"{API}/intro-video", files={**_video(), **_captions()})
    assert res.status_code == 404 and res.json()["detail"] == "Path not found"
    assert _stored(tmp_path, org) == []
    assert (await db.execute(select(Path))).first() is None


async def test_captions_for_a_video_removed_meanwhile_are_refused_and_cleaned_up(
    client, path, org, tmp_path, monkeypatch
):
    assert (await client.put(f"{API}/intro-video", files=_video())).status_code == 200
    _run_before(monkeypatch, "upload_content", lambda: client.delete(f"{API}/intro-video"))
    res = await client.put(f"{API}/intro-video", files=_captions())
    assert res.status_code == 409 and "before its captions" in res.json()["detail"]
    assert _stored(tmp_path, org) == []
    after = (await client.get(API)).json()
    assert not after["intro_video"] and not after["intro_video_captions"]
    assert after["thumbnail_image"] == "cover.png"


async def test_unenrolled_outsider_cannot_open_private_path_media(app, client, path, org, regular_user):
    media = (await client.put(f"{API}/intro-video", files={**_video(), **_captions()})).json()
    _as(app, regular_user.model_copy(update={"id": regular_user.id + 1000}))
    assert (await client.get(API)).status_code == 404
    for key in ("intro_video", "intro_video_captions"):
        url = _url(org, media[key])
        assert (await client.get(url)).status_code == 404
        assert (await client.head(url)).status_code == 404
