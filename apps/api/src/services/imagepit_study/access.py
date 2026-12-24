"""Who may see and change a study plan or a learner's records, and where a training day starts."""
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, Request
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.imagepit_study import StudyPlan, StudyState
from src.db.user_organizations import UserOrganization
from src.db.usergroup_user import UserGroupUser
from src.db.usergroups import UserGroup
from src.services.usergroups.common import (
    advanced_enabled,
    aware,
    is_org_admin,
    load_group,
    managed_group_ids,
    require_group_access,
    require_person,
    utcnow,
)
from src.services.usergroups.windows import ugu_current

TIMEZONE_ENV = "LEARNHOUSE_IMAGEPIT_STUDY_TIMEZONE"
DEFAULT_TIMEZONE = "Asia/Tokyo"


def study_timezone() -> ZoneInfo:
    name = os.environ.get(TIMEZONE_ENV, "").strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as error:
        # Falling back to UTC would move the day boundary to 9:00 in Japan.
        raise RuntimeError(f"{TIMEZONE_ENV} is not a known time zone: {name}") from error


def study_date(moment: datetime) -> date:
    """The training day a moment belongs to. Naive values are UTC."""
    return aware(moment).astimezone(study_timezone()).date()


def study_today() -> date:
    return study_date(utcnow())


def day_state(day: date, today: date) -> StudyState:
    if day == today:
        return "current"
    return "done" if day < today else "planned"


def membership(user_id: int):
    """Current memberships of a person, inherited ones included."""
    return select(UserGroupUser.usergroup_id).where(UserGroupUser.user_id == user_id, ugu_current())


async def require_plan_view(request: Request, db: AsyncSession, user, plan: StudyPlan) -> UserGroup:
    """Members of the group, managers who follow its progress, and group admins."""
    group = await load_group(db, plan.usergroup_id)
    learner = membership(require_person(user)).where(UserGroupUser.usergroup_id == group.id)
    if (await db.execute(learner)).first() is None:
        await require_group_access(request, db, user, group, "progress")
    return group


async def require_plan_edit(request: Request, db: AsyncSession, user, group_id: int) -> UserGroup:
    """Managers who manage the group's members, and group admins."""
    require_person(user)
    group = await load_group(db, group_id)
    await require_group_access(request, db, user, group, "members")
    return group


async def is_member(db: AsyncSession, user_id: int, group_id: int) -> bool:
    return (await db.execute(membership(user_id).where(UserGroupUser.usergroup_id == group_id))).first() is not None


async def _in_org(db: AsyncSession, user_id: int, org_id: int) -> bool:
    return (await db.execute(select(UserOrganization.id).where(
        UserOrganization.user_id == user_id, UserOrganization.org_id == org_id,
    ))).first() is not None


async def followed_groups(
    request: Request, db: AsyncSession, user, learner_id: int, org_id: int,
) -> set[int] | None:
    """Groups through which the caller may read a learner's records.

    None stands for all of them: group admins follow everyone in the
    organization. Managers get the groups whose progress they follow and that
    the learner belongs to right now; without one they are refused.
    """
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
