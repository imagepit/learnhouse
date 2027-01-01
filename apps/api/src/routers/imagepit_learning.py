"""学習運営サービス専用の読み取り口。"""

import os
from hmac import compare_digest
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.users import PublicUser
from src.security.auth import get_current_user
from src.security.features_utils.plan_check import check_org_plan
from src.services.imagepit_learning import activity, gradebook, lessons, outline, people
from src.services.imagepit_learning import models as m
from src.services.paths.paths import list_org_paths
from src.services.usergroups.common import require_person

KEY_FILE = "/run/secrets/learning-ops-link/service-keys"
CACHE_CONTROL = "private, no-store"


def _valid_key(request: Request) -> bool:
    supplied = request.headers.getlist("X-Learning-Ops-Key")
    if len(supplied) != 1 or not supplied[0]:
        return False
    try:
        keys = Path(os.getenv("LEARNHOUSE_LEARNING_OPS_KEY_FILE", KEY_FILE)).read_bytes().splitlines()
    except OSError:
        return False
    candidate = supplied[0].encode("latin1")
    # 鍵を切り替える間も、一致した行で打ち切らない。
    matched = False
    for key in keys:
        matched |= compare_digest(candidate, key.strip())
    return matched


class LearningRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def read(request: Request):
            try:
                if not _valid_key(request):
                    raise HTTPException(401, "Service key required")
                response = await handler(request)
            except RequestValidationError as error:
                response = await request_validation_exception_handler(request, error)
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": CACHE_CONTROL}
                raise
            response.headers["Cache-Control"] = CACHE_CONTROL
            return response

        return read


router = APIRouter(route_class=LearningRoute, include_in_schema=False)
Db = Annotated[AsyncSession, Depends(get_db_session)]


def _person(user=Depends(get_current_user)) -> PublicUser:
    require_person(user)
    return user


Caller = Annotated[PublicUser, Depends(_person)]


@router.get("/session")
async def session(request: Request, db: Db, user: Caller, org_slug: str) -> m.Session:
    return await people.session(request, db, user, org_slug)


@router.get("/members")
async def members(db: Db, org_id: int) -> m.Members:
    return await people.members(db, org_id)


@router.get("/learners/{user_id}")
async def learner(request: Request, db: Db, user: Caller, user_id: int, org_id: int) -> m.Learner:
    return await people.learner(request, db, user, user_id, org_id)


@router.get("/paths")
async def paths(request: Request, db: Db, user: Caller, org_id: int) -> list[m.Path]:
    await people.require_org(db, user.id, org_id)
    await check_org_plan(org_id, "pro", "Paths", db, feature="paths")
    return [m.Path.model_validate(p) for p in await list_org_paths(request, org_id, user, db)]


@router.post("/materials")
async def materials(db: Db, user: Caller, query: m.MaterialQuery) -> m.Materials:
    await people.require_org(db, user.id, query.org_id)
    return await outline.materials(db, query)


@router.get("/paths/{path_uuid}")
async def path(request: Request, db: Db, user: Caller, org_id: int, path_uuid: str) -> m.Outline:
    await people.require_org(db, user.id, org_id)
    await check_org_plan(org_id, "pro", "Paths", db, feature="paths")
    return await outline.path_outline(request, db, user, org_id, path_uuid)


@router.get("/learners/{user_id}/paths")
async def learner_paths(request: Request, db: Db, user: Caller, user_id: int, org_id: int) -> list[m.Enrollment]:
    await people.require_learner(request, db, user, user_id, org_id)
    return await outline.enrollments(db, user_id, org_id)


@router.get("/learners/{user_id}/paths/{path_uuid}")
async def learner_path(request: Request, db: Db, user: Caller, user_id: int, org_id: int, path_uuid: str) -> m.PathStatus:
    await people.require_learner(request, db, user, user_id, org_id)
    enrolled = await outline.enrolled_paths(db, user_id, org_id)
    path = next((p for p in enrolled if p.path_uuid == path_uuid), None)
    if path is None:
        raise HTTPException(404, "Path not found")
    return await outline.path_status(db, path, user_id)


@router.post("/learners/{user_id}/activity")
async def learner_activity(request: Request, db: Db, user: Caller, user_id: int, query: m.ActivityQuery) -> m.ActivityLog:
    await people.require_learner(request, db, user, user_id, query.org_id)
    return await activity.activity_log(db, user_id, query)


@router.get("/lessons/{activity_uuid}")
async def lesson(request: Request, db: Db, user: Caller, activity_uuid: str) -> m.Reader:
    return await lessons.reader(request, db, user, activity_uuid)


@router.get("/courses/{course_uuid}/gradebook")
async def course_gradebook(request: Request, db: Db, user: Caller, course_uuid: str) -> m.Gradebook:
    return await gradebook.gradebook(request, course_uuid, user, db)
