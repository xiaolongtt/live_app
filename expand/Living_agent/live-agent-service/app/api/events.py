"""直播事件入口。

薄 HTTP 层：接收请求、由 Pydantic 校验成 ``LiveEvent``，交给事件分发器，
返回弹幕回复结果。这里不包含任何业务逻辑。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.dependencies import get_dispatcher
from app.api.schemas import LiveEvent, ReplyResult
from app.events.dispatcher import EventDispatcher

router = APIRouter(tags=["events"])


@router.post("/api/v1/events", response_model=ReplyResult)
async def ingest_event(
    event: LiveEvent,
    dispatcher: EventDispatcher = Depends(get_dispatcher),
) -> ReplyResult:
    """接收直播事件：跑弹幕回复主链路，并旁路投喂 Host Copilot。

    完整链路：HTTP 请求 → Pydantic 校验 → 回复图 → 旁路 Buffer → JSON 响应。
    """
    return await dispatcher.dispatch(event)
