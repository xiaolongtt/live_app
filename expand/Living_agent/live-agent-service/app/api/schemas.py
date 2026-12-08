"""API 请求 / 响应契约。

请求体直接复用领域模型（``LiveEvent``），响应体复用各业务域的产出
（``ReplyResult`` / ``HostInsight`` / ``ModerationReview``），保证「领域结构 == API 结构」。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.copilot.schemas import HostInsight
from app.events.models import LiveEvent
from app.moderation.schemas import ModerationReview, ReviewStatus, UserRiskResult
from app.reply.schemas import ReplyResult

__all__ = [
    "AnalyzeRequest",
    "AnalyzeUserRequest",
    "HealthResponse",
    "HostInsight",
    "LiveEvent",
    "ModerationReview",
    "ReplyResult",
    "ReviewDecisionRequest",
    "ReviewStatus",
    "UserRiskResult",
]


class HealthResponse(BaseModel):
    """存活探测响应体。"""

    status: str


class AnalyzeRequest(BaseModel):
    """``POST /api/v1/copilot/analyze`` 的请求体（Room 侧 Debug 接口）。"""

    room_id: int
    live_session_id: str
    messages: list[str] = Field(..., min_length=1)


class AnalyzeUserRequest(BaseModel):
    """``POST /api/v1/moderation/analyze-user`` 的请求体（User 侧 Debug 接口）。"""

    room_id: int
    live_session_id: str
    user_id: int
    messages: list[str] = Field(..., min_length=1)
    threshold: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="覆盖默认的 Moderation 阈值；不传则用 MODERATION_AI_THRESHOLD",
    )


class ReviewDecisionRequest(BaseModel):
    """``POST /api/v1/moderation/reviews/{review_id}/decision`` 的请求体。

    第二阶段只记录决策，**不会**真正下发禁言。
    """

    status: ReviewStatus
    note: str | None = Field(default=None, description="管理员备注")
