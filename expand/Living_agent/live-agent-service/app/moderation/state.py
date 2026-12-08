"""UserRiskGraph 的状态定义（需求文档第 30 节）。

它只承载**一个用户在一个行为窗口内**的分析过程，与 Room 侧状态完全分离：
群体行为与个体行为是两条独立流水线（需求文档第 28 节）。
"""

from __future__ import annotations

from typing import Any, TypedDict


class UserRiskState(TypedDict, total=False):
    """单个用户风险分析的状态。"""

    # ---- 输入 ----
    room_id: int
    live_session_id: str
    user_id: int
    messages: list[str]  # 该用户在当前行为窗口内的发言
    message_count: int

    # ---- calculate_behavior_features 产出（纯代码特征）----
    messages_per_minute: float
    duplicate_count: int
    repeat_ratio: float
    similar_message_ratio: float
    same_message_max_repeat: int
    mention_frequency: float
    risk_candidate: bool
    rule_trigger: str | None  # 追加字段：命中的规则名，供日志使用

    # ---- analyze_user_risk 产出 ----
    risk_type: str | None
    probability: float | None
    severity: str | None
    reason: str | None
    evidence: list[str]
    recommended_action: str | None  # 追加字段：给管理员的建议动作
    llm_used: bool  # 追加字段：是否真的调用了 LLM

    # ---- threshold_check 产出 ----
    threshold: float
    requires_review: bool

    # ---- create_review 产出 ----
    review: dict[str, Any]  # 追加字段：完整的 ModerationReview（dict 形式）
    review_id: str | None

    # ---- 失败兜底 ----
    error: str | None
