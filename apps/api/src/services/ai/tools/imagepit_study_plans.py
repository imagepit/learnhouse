"""グループの担当者がMCPから学習日程を読み書きする。"""

from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, Field, StringConstraints

from src.db.users import APITokenUser
from src.security.rbac import AccessAction
from src.services.ai.tools import refs
from src.services.ai.tools.base import (
    ActionTier,
    ToolContext,
    ToolDenied,
    ToolSpec,
    require_approval,
)
from src.services.imagepit_learning import schedules

_READ_DAYS = 41


class Group(BaseModel, extra="forbid"):
    usergroup_uuid: str = Field(min_length=1, max_length=100)


class Plan(Group):
    plan_id: int = Field(gt=0, description="list_study_plans で取得した日程の id")


class Holiday(BaseModel, extra="forbid"):
    date: date
    name: str = Field(default="", max_length=200)


class Draft(Group):
    path_uuid: str
    start_date: date
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(
        default=[0, 1, 2, 3, 4], min_length=1, max_length=7, description="月曜が0、日曜が6。省略時は月曜から金曜。"
    )
    days_per_chapter: int = Field(default=1, ge=1, le=60)
    elective_uuids: list[str] = Field(default_factory=list, max_length=100, description="追加する選択コースのUUID")
    holidays: list[Holiday] = Field(default_factory=list, max_length=400)


class Section(BaseModel, extra="forbid"):
    activity_uuid: str
    section_id: str = ""


class Entry(BaseModel, extra="forbid"):
    date: date
    course_uuid: str
    chapter_uuid: str
    theme: str = Field(default="", max_length=200)
    sections: list[Section] = Field(default_factory=list, max_length=200, description="省略または空なら章全体")


class Schedule(BaseModel, extra="forbid"):
    entries: list[Entry] = Field(max_length=1000, description="同じ日に複数の章を指定する場合は章ごとに1件")
    holidays: list[Holiday] = Field(default_factory=list, max_length=400)


class Write(Group):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    schedule: Schedule


class Register(Write):
    path_uuid: str


class Update(Write, Plan):
    version: int
    today: date


@asynccontextmanager
async def _connection(ctx: ToolContext, p: Group):
    if isinstance(ctx.user, APITokenUser):
        raise ToolDenied("not_for_api_tokens", "学習日程には本人のログインが必要です。OAuthで接続してください。")
    try:
        group = await refs.load(ctx, "usergroup", p.usergroup_uuid)
    except HTTPException:
        raise schedules.refused("STUDY_FORBIDDEN") from None

    async with schedules.connect(ctx.user, ctx.org.id) as client:
        # /plans/{id} は受講者も読める。画面の「学習日程」と同じ担当者に限る。
        session = await schedules.request(client, "GET", "session")
        if session["user"]["id"] != ctx.user.id or not any(
            g["id"] == group.id and g["members"] is True for g in session["groups"]
        ):
            raise schedules.refused("STUDY_FORBIDDEN")
        yield client, group.id


async def _plans(client, group_id):
    return await schedules.request(client, "GET", f"groups/{group_id}/plans")


async def _summary(client, group_id, plan_id):
    # 詳細取得と更新のURLにはグループがない。承認対象と別グループの日程を扱わせない。
    for plan in await _plans(client, group_id):
        if plan["id"] == plan_id:
            return plan
    raise ToolDenied("study_not_found", "このグループに日程がありません。一覧から選び直してください。")


async def _list(ctx: ToolContext, p: Group):
    async with _connection(ctx, p) as (client, group_id):
        return {"plans": await _plans(client, group_id)}


async def _read(ctx: ToolContext, p: Plan):
    async with _connection(ctx, p) as (client, group_id):
        for _ in range(2):
            plan = await _summary(client, group_id, p.plan_id)
            first = date.fromisoformat(plan["first_date"])
            last = date.fromisoformat(plan["last_date"])
            if not 0 <= (last - first).days < 1096:
                raise schedules.refused("STUDY_RANGE_INVALID")
            days, holidays = [], []
            for offset in range(0, (last - first).days + 1, _READ_DAYS):
                start = first + timedelta(days=offset)
                end = start + timedelta(days=min(_READ_DAYS - 1, (last - start).days))
                part = await schedules.request(
                    client, "GET", f"plans/{p.plan_id}", params={"start": start, "end": end}
                )
                if part["version"] != plan["version"] or part["today"] != plan["today"]:
                    break
                days.extend(part["days"])
                holidays.extend(part["holidays"])
            else:
                return {**plan, "days": days, "holidays": holidays}
        raise schedules.refused("STUDY_PLAN_CHANGED")


async def _draft(ctx: ToolContext, p: Draft):
    async with _connection(ctx, p) as (client, group_id):
        body = p.model_dump(mode="json", exclude={"usergroup_uuid"})
        return {"entries": await schedules.request(client, "POST", f"groups/{group_id}/draft", body=body)}


async def _before_approval(ctx: ToolContext, p: Write):
    # 担当外のグループ名を承認画面に出さない。承認後は実行時に改めて確かめる。
    if not ctx.approved:
        async with _connection(ctx, p) as (client, group_id):
            if isinstance(p, Update):
                await _summary(client, group_id, p.plan_id)


async def _write(ctx: ToolContext, p: Write):
    require_approval(ctx, "日程の登録と変更には本人の承認が必要です。", person=True)
    async with _connection(ctx, p) as (client, group_id):
        body = p.model_dump(mode="json", exclude={"usergroup_uuid", "plan_id"})
        if isinstance(p, Update):
            await _summary(client, group_id, p.plan_id)
            return await schedules.request(client, "PUT", f"plans/{p.plan_id}", body=body)
        return await schedules.request(client, "POST", f"groups/{group_id}/plans", body=body)


def _approval(p: Write) -> str:
    days = {entry.date for entry in p.schedule.entries}
    period = f"{min(days)}〜{max(days)}、" if days else ""
    action = "明日以降を全部置き換える" if isinstance(p, Update) else "登録する"
    return f"{p.usergroup_uuid} の学習日程を{action}（{period}学習日数 {len(days)}日）"


SPECS: list[ToolSpec] = [
    ToolSpec(
        name="list_study_plans",
        description="担当グループの学習日程を一覧で取得する。本人のログイン（OAuth）での接続が必要。",
        params_model=Group,
        tier=ActionTier.READ,
        rights_bucket=None,
        access_action=AccessAction.READ,
        execute=_list,
    ),
    ToolSpec(
        name="get_study_plan",
        description="担当グループの日程を全期間取得する。変更時はこの version と today を使う。本人のログイン（OAuth）での接続が必要。",
        params_model=Plan,
        tier=ActionTier.READ,
        rights_bucket=None,
        access_action=AccessAction.READ,
        execute=_read,
    ),
    ToolSpec(
        name="draft_study_plan",
        description="学習パスと開始日から章ごとの予定案を作る。保存はしない。本人のログイン（OAuth）での接続が必要。",
        params_model=Draft,
        tier=ActionTier.READ,
        rights_bucket=None,
        access_action=AccessAction.READ,
        execute=_draft,
    ),
    # create_ で始まる道具ではグループは親扱いになり、承認文のUUIDが名前に置き換わらない。
    ToolSpec(
        name="register_study_plan",
        description="担当グループの学習日程を登録する。過去と今日も指定でき、受講者にすぐ表示される。",
        params_model=Register,
        tier=ActionTier.CREATE,
        rights_bucket=None,
        access_action=AccessAction.CREATE,
        target_param="usergroup_uuid",
        target_kind="usergroup",
        execute=_write,
        preflight=_before_approval,
        api_tokens=False,
        approval=True,
        summarize=_approval,
    ),
    ToolSpec(
        name="update_study_plan",
        description=(
            "明日以降を全部置き換え、受講者にすぐ表示する。get_study_plan の version と today をそのまま渡す。"
            "変更しない日も含めて明日以降の全学習日と休みを渡す。whole_chapter が真の章は sections を空にする。"
        ),
        params_model=Update,
        tier=ActionTier.EDIT,
        rights_bucket=None,
        access_action=AccessAction.UPDATE,
        target_param="usergroup_uuid",
        target_kind="usergroup",
        execute=_write,
        preflight=_before_approval,
        api_tokens=False,
        approval=True,
        summarize=_approval,
    ),
]
