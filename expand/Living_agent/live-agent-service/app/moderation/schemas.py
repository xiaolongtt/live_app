"""用户行为风险的数据结构与契约（需求文档第 16 / 19 / 24 节）。

注意：**统一采用中性的行为分类**，禁止使用 `BLACK_FAN` 这类带人格判断的标签。
系统只描述「可观察到的直播间行为」，不推断用户身份、人格或真实动机
（需求文档第 43 节原则 6）。
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from app.analysis.schemas import Severity


class RiskType(str, Enum):
    """行为风险类型（需求文档第 16 节）。"""

    NORMAL = "NORMAL"
    SPAM = "SPAM"
    REPETITIVE = "REPETITIVE"
    HARASSMENT = "HARASSMENT"
    ABUSE = "ABUSE"
    PROVOCATION = "PROVOCATION"
    ADVERTISEMENT = "ADVERTISEMENT"


class RecommendedAction(str, Enum):
    """给管理员的处置建议。

    第二阶段**只生成建议**，绝不自动执行禁言（需求文档第 23 节）。
    """

    IGNORE = "IGNORE"
    WATCH = "WATCH"
    REVIEW_FOR_MUTE = "REVIEW_FOR_MUTE"


class ReviewStatus(str, Enum):
    """管理员审核状态（需求文档第 24 节）。"""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    WATCHING = "WATCHING"


class BehaviorFeatures(BaseModel):
    """纯代码计算出的行为特征（需求文档第 17 节）。"""

    message_count: int
    messages_per_minute: float
    duplicate_count: int
    repeat_ratio: float
    similar_message_ratio: float
    same_message_max_repeat: int
    mention_frequency: float


class UserRiskAnalysis(BaseModel):
    """单用户风险分析结果（需求文档第 19 节）。

    这**同时是 LLM Structured Output 的目标 Schema**。
    """

    user_id: int
    risk_type: RiskType
    probability: float = Field(..., description="风险概率，0~1")
    severity: Severity
    reason: str = Field(..., description="判断理由（只描述行为，不推断人格）")
    evidence: list[str] = Field(..., description="最近行为证据（原始发言片段）")
    recommended_action: RecommendedAction


class ModerationReview(BaseModel):
    """交给管理员的人工审核任务（需求文档第 24 节）。

    超过阈值只代表「需要人工看一眼」，不代表用户一定违规。
    """

    review_id: str
    room_id: int
    live_session_id: str
    user_id: int
    risk_type: RiskType
    probability: float
    severity: Severity
    reason: str
    evidence: list[str]
    recommended_action: RecommendedAction
    status: ReviewStatus = ReviewStatus.PENDING
    created_at: int
    decision_note: str | None = None


class UserRiskResult(BaseModel):
    """``POST /api/v1/moderation/analyze-user`` 的响应（Debug / 联调用）。

    它把「行为特征 → 风险判断 → 是否创建审核」整条链路摊开给调用方，
    便于不接 Java 侧也能独立验证。
    """

    user_id: int
    room_id: int
    live_session_id: str
    features: BehaviorFeatures
    risk_type: RiskType
    probability: float
    severity: Severity
    reason: str
    evidence: list[str]
    recommended_action: RecommendedAction
    threshold: float
    requires_review: bool
    review: ModerationReview | None = None
    error: str | None = None
