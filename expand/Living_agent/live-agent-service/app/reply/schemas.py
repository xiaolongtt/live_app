"""弹幕自动回复的出参契约。"""

from __future__ import annotations

from pydantic import BaseModel


class ReplyResult(BaseModel):
    """``POST /api/v1/events`` 返回的统一结果。

    ``thread_id`` 是该场直播的会话键（``room:{id}:session:{id}``），
    与 LangGraph 的 thread_id、消息缓冲区的 key 完全一致。
    """

    success: bool
    event_id: str
    processed: bool
    response: str | None = None
    thread_id: str
