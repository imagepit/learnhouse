from fastapi import HTTPException, Request
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.organizations import Organization
from src.db.paths import Path
from src.db.user_organizations import UserOrganization
from src.db.usergroup_user import UserGroupUser
from src.db.usergroups import UserGroup
from src.db.users import User
from src.services.imagepit_learning import models as m
from src.services.usergroups.common import (
    advanced_enabled,
    is_org_admin,
    managed_group_ids,
    org_groups,
    require_person,
)
from src.services.usergroups.windows import ugu_current


def membership(user_id: int):
    """継承分を含む現在の所属。"""
    return select(UserGroupUser.usergroup_id).where(UserGroupUser.user_id == user_id, ugu_current())


async def is_member(db: AsyncSession, user_id: int, group_id: int) -> bool:
    return (await db.execute(membership(user_id).where(UserGroupUser.usergroup_id == group_id))).first() is not None


async def _in_org(db: AsyncSession, user_id: int, org_id: int) -> bool:
    return (await db.execute(select(UserOrganization.id).where(
        UserOrganization.user_id == user_id, UserOrganization.org_id == org_id,
    ))).first() is not None


async def followed_groups(
    request: Request, db: AsyncSession, user, learner_id: int, org_id: int,
) -> set[int] | None:
    """管理者は全員、それ以外は進捗を見られる所属グループに限る。"""
    caller_id = require_person(user)
    if await is_org_admin(request, db, user, org_id):
        if not await _in_org(db, learner_id, org_id):
            raise HTTPException(404, "User not found")
        return None
    groups: set[int] = set()
    if await _in_org(db, caller_id, org_id) and await advanced_enabled(db, org_id):
        groups = await managed_group_ids(db, caller_id, org_id, "progress")
        groups &= set((await db.execute(membership(learner_id))).scalars().all())
    if not groups:
        raise HTTPException(403, "You don't have permission to see this learner's records")
    return groups


async def require_org(db: AsyncSession, user_id: int, org_id: int) -> None:
    if not await _in_org(db, user_id, org_id):
        raise HTTPException(403, "Organization membership required")


async def current_groups(db: AsyncSession, user_id: int, org_id: int) -> list[int]:
    query = membership(user_id).where(UserGroupUser.org_id == org_id).distinct().order_by(UserGroupUser.usergroup_id)
    return list((await db.exec(query)).all())


async def session(request: Request, db: AsyncSession, user, slug: str) -> m.Session:
    org = (await db.exec(select(Organization).where(Organization.slug == slug))).first()
    if org is None:
        raise HTTPException(404, "Organization not found")
    admin = await is_org_admin(request, db, user, org.id)
    if not admin:
        await require_org(db, user.id, org.id)
    joined = await current_groups(db, user.id, org.id)
    progress, members = set(), set()
    if not admin and await advanced_enabled(db, org.id):
        progress = await managed_group_ids(db, user.id, org.id, "progress")
        members = await managed_group_ids(db, user.id, org.id, "members")
    return m.Session(user=user, org=org, admin=admin, groups=[
        m.Group(id=g.id, name=g.name, member=g.id in joined,
                progress=admin or g.id in progress, members=admin or g.id in members)
        for g in await org_groups(db, org.id)
        if admin or g.id in joined or g.id in progress or g.id in members
    ])


async def members(db: AsyncSession, org_id: int) -> m.Members:
    if not await db.get(Organization, org_id):
        raise HTTPException(404, "Organization not found")
    users = (select(User.id).join(UserOrganization, UserOrganization.user_id == User.id)
             .where(UserOrganization.org_id == org_id, User.signup_method.is_distinct_from("anonymized")).distinct())
    groups = select(UserGroup.id).where(UserGroup.org_id == org_id)
    paths = select(Path.path_uuid).where(Path.org_id == org_id)
    return m.Members(user_ids=sorted((await db.exec(users)).all()), group_ids=sorted((await db.exec(groups)).all()),
                     path_uuids=sorted((await db.exec(paths)).all()))


async def require_learner(
    request: Request, db: AsyncSession, user, user_id: int, org_id: int,
) -> set[int] | None:
    own = user_id == user.id
    groups = None if own else await followed_groups(request, db, user, user_id, org_id)
    if own or groups is not None:
        await require_org(db, user_id, org_id)
    return groups


async def learner(request: Request, db: AsyncSession, user, user_id: int, org_id: int) -> m.Learner:
    groups = await require_learner(request, db, user, user_id, org_id)
    person = (await db.exec(select(User.id, User.username, User.first_name, User.last_name)
                            .where(User.id == user_id))).one()
    return m.Learner(user=person, self=user.id == user_id,
                     groups=None if groups is None else sorted(groups),
                     member_groups=sorted(groups) if groups is not None else await current_groups(db, user_id, org_id))
