"""Host Copilot 的对外交付结构。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.analysis.schemas import HotQuestion, HotTopic, RoomAlert


class HostInsight(BaseModel):
    """交给主播后台的最终洞察（需求文档 FR-11）。

    它是 :class:`~app.analysis.schemas.BatchAnalysis` 与房间/窗口信息聚合后的
    产物，也是 ``GET /api/v1/copilot/{room_id}/{live_session_id}`` 的响应体。
    """

    room_id: int
    live_session_id: str
    window_start: int
    window_end: int
    hot_questions: list[HotQuestion] = Field(default_factory=list)
    hot_topics: list[HotTopic] = Field(default_factory=list)
    alerts: list[RoomAlert] = Field(default_factory=list)
    suggestion: str | None = None
