"""学習日程を持つ学習運営サービスに、MCPに接続した本人として問い合わせる。"""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx

from src.db.users import PublicUser
from src.security.auth import create_access_token
from src.security.session_context import get_session_provenance, session_claims
from src.services.ai.tools.base import ToolDenied

_REASONS = {
    "STUDY_PLAN_EXISTS": "この学習パスにはすでに日程があります。一覧から日程を選んで変更してください。",
    "STUDY_PLAN_CHANGED": "日程または今日の日付が変わりました。日程を読み直して変更してください。",
    "STUDY_DAY_STARTED": "今日までの日程は変更できません。学習日と休みは明日以降だけを指定してください。",
    "STUDY_HOLIDAY_CONFLICT": "学習日と休みが重なっています。どちらかの日付を変更してください。",
    "STUDY_PLAN_EMPTY": "学習日がありません。章を選び、少なくとも1日の予定を入れてください。",
    "STUDY_PLAN_TOO_LONG": "日程が長すぎます。3年以内、合計1,000件以内に収めてください。",
    "STUDY_MATERIAL_UNAVAILABLE": "学習パスで使えないコースか章です。予定案を作り直して選んでください。",
    "STUDY_SECTION_UNAVAILABLE": "指定した節が章にありません。章と節の組み合わせを確認してください。",
    "STUDY_RANGE_INVALID": "読み取る期間が正しくありません。開始日から41日以内を指定してください。",
    "STUDY_FORBIDDEN": "このグループの日程を扱う権限がありません。担当グループと管理権限を確認してください。",
}


def refused(code: str) -> ToolDenied:
    return ToolDenied(code, _REASONS[code])


def _unavailable() -> ToolDenied:
    return ToolDenied(
        "study_service_unavailable",
        "学習運営サービスから応答を確認できません。復旧後に日程を読み直してから操作してください。",
    )


@asynccontextmanager
async def connect(user: PublicUser, org_id: int):
    upstream = os.getenv("LEARNHOUSE_LEARNING_OPS_UPSTREAM", "")
    # docker/start.sh と同じく、ホスト名とポートだけを受け付ける。
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*:[1-9][0-9]{0,4}", upstream)
        or int(upstream.split(":")[1]) > 65535
    ):
        raise ToolDenied(
            "study_service_disabled", "学習運営サービスの接続先が未設定または不正です。日程の操作は使えません。"
        )

    provenance = get_session_provenance()
    token = create_access_token(
        data={
            "sub": user.email,
            "purpose": "session",
            **session_claims(provenance.amr if provenance else None, org_id),
        },
        expires_delta=timedelta(minutes=5),
    )
    async with httpx.AsyncClient(
        base_url=f"http://{upstream}/learning-ops/api/",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
        trust_env=False,
        follow_redirects=False,
    ) as client:
        try:
            yield client
        except httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, OverflowError:
            # 通信例外や不正な応答にはリクエストや本文が含まれ得る。
            raise _unavailable() from None


async def request(client: httpx.AsyncClient, method: str, path: str, *, params=None, body=None):
    headers = {}
    if body is not None:
        headers = {"Origin": f"http://{client.base_url.netloc.decode()}", "Content-Type": "application/json"}
    async with asyncio.timeout(10):
        response = await client.request(method, path, params=params, headers=headers, json=body)
    if response.is_success:
        return response.json()
    if response.status_code in (401, 403):
        raise refused("STUDY_FORBIDDEN")
    if response.status_code == 404:
        raise ToolDenied(
            "study_not_found", "日程または学習パスが見つかりません。一覧と公開状態を確認してください。"
        )
    if response.status_code in (409, 422):
        data = response.json()
        detail = data.get("detail") if isinstance(data, dict) else None
        code = detail.get("code") if isinstance(detail, dict) else None
        if code in _REASONS:
            raise refused(code)
        raise ToolDenied("invalid_args", "日程を保存できません。入力した日付、教材、件数を確認してください。")
    raise _unavailable()
