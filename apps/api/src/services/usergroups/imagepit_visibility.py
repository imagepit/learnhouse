"""Which people and groups a member of an organization may see (IMAGEPIT).

Client companies share one organization and get one group each, so "same
organization" is not enough to show somebody's name or a group's name.

The organization's staff (admins, maintainers and roles that open the
dashboard, such as instructors) see everyone. Anyone else sees themselves, the
current members of their own groups, the members of the groups they manage,
and the staff. Every check goes by the role held in that one organization.

These functions are about people. Callers let API tokens and internal calls
through before asking, and keep judging those by their own rights.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import ColumnElement, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.roles import Role
from src.db.user_organizations import UserOrganization
from src.db.usergroup_user import UserGroupUser
from src.db.usergroups import UserGroup
from src.db.users import User
from src.security.org_auth import get_user_org_role, is_org_admin
from src.security.rbac.constants import ADMIN_OR_MAINTAINER_ROLE_IDS
from src.services.orgs.invitations.policy import occupies_seat
from src.services.usergroups.common import managed_group_ids
from src.services.usergroups.windows import ugu_current


async def _is_staff(db: AsyncSession, user_id: int, org_id: int) -> bool:
    if await is_org_admin(user_id, org_id, db):
        return True
    return occupies_seat(await get_user_org_role(user_id, org_id, db))


async def _staff_role_ids(db: AsyncSession, org_id: int) -> set[int]:
    """Of the roles held in the organization, the ones that make someone staff."""
    held = select(UserOrganization.role_id).where(UserOrganization.org_id == org_id)
    roles = (await db.execute(select(Role).where(Role.id.in_(held)))).scalars().all()  # type: ignore[union-attr]
    return set(ADMIN_OR_MAINTAINER_ROLE_IDS) | {role.id for role in roles if occupies_seat(role)}  # type: ignore[misc]


async def visible_group_ids(db: AsyncSession, user_id: int, org_id: int) -> Optional[set[int]]:
    """Groups the person may see, or None when there is no limit."""
    if await _is_staff(db, user_id, org_id):
        return None
    joined = (await db.execute(
        select(UserGroupUser.usergroup_id)
        .join(UserGroup, UserGroup.id == UserGroupUser.usergroup_id)  # type: ignore[arg-type]
        .where(UserGroupUser.user_id == user_id, UserGroup.org_id == org_id, ugu_current())
    )).scalars().all()
    return set(joined) | await managed_group_ids(db, user_id, org_id)


async def visible_people(db: AsyncSession, user_id: int, org_id: int) -> Optional[ColumnElement[bool]]:
    """Condition on ``User`` for the people the person may see, or None when
    there is no limit. Apply it in the query, before any LIMIT."""
    group_ids = await visible_group_ids(db, user_id, org_id)
    if group_ids is None:
        return None
    members = select(UserGroupUser.user_id).where(
        UserGroupUser.usergroup_id.in_(group_ids), ugu_current()  # type: ignore[attr-defined]
    )
    staff = select(UserOrganization.user_id).where(
        UserOrganization.org_id == org_id,
        UserOrganization.role_id.in_(await _staff_role_ids(db, org_id)),  # type: ignore[attr-defined]
    )
    return or_(User.id == user_id, User.id.in_(members), User.id.in_(staff))  # type: ignore[union-attr]


async def visible_people_ids(db: AsyncSession, user_id: int, org_id: int) -> Optional[set[int]]:
    """:func:`visible_people` as ids, for filtering outside a query."""
    condition = await visible_people(db, user_id, org_id)
    if condition is None:
        return None
    return set((await db.execute(select(User.id).where(condition))).scalars().all())  # type: ignore[arg-type]


async def can_see_person(db: AsyncSession, user_id: int, target_id: int, org_id: int) -> bool:
    condition = await visible_people(db, user_id, org_id)
    if condition is None:
        return True
    return (await db.execute(select(User.id).where(User.id == target_id, condition))).first() is not None
