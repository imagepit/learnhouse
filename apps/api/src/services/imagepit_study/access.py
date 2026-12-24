"""Who may see and change a study plan, and where a training day starts."""
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Request
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.imagepit_study import StudyPlan, StudyState
from src.db.usergroup_user import UserGroupUser
from src.db.usergroups import UserGroup
from src.services.usergroups.common import aware, load_group, require_group_access, require_person, utcnow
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
