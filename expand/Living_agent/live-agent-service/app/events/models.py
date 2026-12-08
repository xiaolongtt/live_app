"""统一的直播事件领域模型。

``LiveEvent`` 是整个服务**唯一的强类型入口**：无论后续是走「弹幕自动回复」
还是「Host Copilot 批量分析」，上游事件都先被归一化成这个结构。
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class EventType(str, Enum):
    """支持的直播事件类型。"""

    DANMAKU = "DANMAKU"
    GIFT = "GIFT"
    USER_ENTER = "USER_ENTER"
    USER_LEAVE = "USER_LEAVE"
    LIVE_START = "LIVE_START"
    LIVE_END = "LIVE_END"


class LiveEvent(BaseModel):
    """进入服务流水线的一个已校验直播事件。

    ``payload`` 刻意保持为自由形态的 dict：每种事件类型携带不同的内容
    （DANMAKU 有 ``content``，GIFT 有礼物元数据……），在 Java Bridge 契约
    最终确定前先保持松散类型，避免过度建模。
    """

    event_id: str
    event_type: EventType
    room_id: int
    live_session_id: str
    user_id: int | None = None
    timestamp: int = Field(..., description="毫秒级 Unix 时间戳")
    payload: dict[str, Any] = Field(default_factory=dict)
