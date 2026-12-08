"""UserRiskGraph 的节点。

节点保持「薄」：特征计算在 :mod:`app.moderation.rules`，风险分类在
:mod:`app.moderation.analyzer`，存储交给 :mod:`app.moderation.repository`。
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from app.config.settings import Settings
from app.moderation.analyzer import UserRiskAnalyzer
from app.moderation.repository import ModerationReviewRepository
from app.moderation.rules import calculate_behavior_features, detect_rule_trigger
from app.moderation.schemas import (
    BehaviorFeatures,
    ModerationReview,
    RecommendedAction,
    ReviewStatus,
    RiskType,
)
from app.moderation.state import UserRiskState

logger = logging.getLogger(__name__)

# 单条发言最大字符数：超长内容截断，避免把 Prompt 撑爆
_MAX_MESSAGE_CHARS = 500


def now_ms() -> int:
    """当前毫秒时间戳。"""
    return int(time.time() * 1000)


def _new_review_id() -> str:
    return f"rev_{uuid.uuid4().hex[:12]}"


class UserRiskNodes:
    """持有依赖的用户风险节点集合。"""

    def __init__(
        self,
        analyzer: UserRiskAnalyzer,
        repository: ModerationReviewRepository,
        *,
        settings: Settings,
    ) -> None:
        self._analyzer = analyzer
        self._repository = repository
        self._settings = settings

    # -- load_user_window --------------------------------------------------

    async def load_user_window(self, state: UserRiskState) -> dict[str, Any]:
        """规整该用户本窗口内的发言（去空白、截断超长、限制条数）。"""
        raw = state.get("messages") or []
        messages: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                continue
            text = item.strip()
            if not text:
                continue
            if len(text) > _MAX_MESSAGE_CHARS:
                text = text[: _MAX_MESSAGE_CHARS]
            messages.append(text)
        if self._settings.user_behavior_max_messages > 0:
            messages = messages[-self._settings.user_behavior_max_messages :]
        return {"messages": messages, "message_count": len(messages)}

    # -- calculate_behavior_features ---------------------------------------

    async def calculate_behavior_features(self, state: UserRiskState) -> dict[str, Any]:
        """纯 Python 计算行为特征，并做规则预筛（第 17 / 18 节）。

        规则能判断的事情不调用 LLM —— ``risk_candidate`` 为 False 时，
        整条流水线到此结束，不产生任何 AI 调用。
        """
        messages = state.get("messages") or []
        features = calculate_behavior_features(
            messages,
            window_seconds=self._settings.user_behavior_window_seconds,
        )
        rule = detect_rule_trigger(features, self._settings)
        return {
            "messages_per_minute": features.messages_per_minute,
            "duplicate_count": features.duplicate_count,
            "repeat_ratio": features.repeat_ratio,
            "similar_message_ratio": features.similar_message_ratio,
            "same_message_max_repeat": features.same_message_max_repeat,
            "mention_frequency": features.mention_frequency,
            "risk_candidate": rule is not None,
            "rule_trigger": rule,
        }

    # -- analyze_user_risk -------------------------------------------------

    async def analyze_user_risk(self, state: UserRiskState) -> dict[str, Any]:
        """调用风险分析器；任何异常都不外抛（第 35 节：宁愿不判，也不要错判）。"""
        user_id = int(state.get("user_id") or 0)
        messages = state.get("messages") or []

        try:
            analysis = await self._analyzer.analyze(user_id, messages, _features_of(state))
            used_llm = bool(getattr(self._analyzer, "used_llm", False))
            error: str | None = None
        except Exception as exc:  # 兜底捕获一切：风险流水线不允许打穿主流程
            logger.exception("用户风险分析失败：user_id=%s message_count=%s", user_id, len(messages))
            analysis = None
            used_llm = False
            error = f"{type(exc).__name__}: {exc}"

        if analysis is None:
            # 分析失败：不创建任何处罚任务，只保留规则层监控
            return {
                "risk_type": None,
                "probability": None,
                "severity": None,
                "reason": None,
                "evidence": [],
                "recommended_action": RecommendedAction.IGNORE.value,
                "llm_used": used_llm,
                "error": error,
            }

        return {
            "risk_type": analysis.risk_type.value,
            "probability": analysis.probability,
            "severity": analysis.severity.value,
            "reason": analysis.reason,
            "evidence": analysis.evidence,
            "recommended_action": analysis.recommended_action.value,
            "llm_used": used_llm,
            "error": error,
        }

    # -- threshold_check ---------------------------------------------------

    async def threshold_check(self, state: UserRiskState) -> dict[str, Any]:
        """超过主播配置的阈值才需要人工审核（第 21 节）。"""
        probability = state.get("probability")
        threshold = float(state.get("threshold") or 0.0)
        requires_review = probability is not None and float(probability) >= threshold
        return {"requires_review": requires_review, "threshold": threshold}

    # -- create_review -----------------------------------------------------

    async def create_review(self, state: UserRiskState) -> dict[str, Any]:
        """创建（或刷新）管理员审核任务。

        **只创建待审核任务，绝不执行任何处罚**（第 23 节）。
        """
        review = ModerationReview(
            review_id=_new_review_id(),
            room_id=int(state.get("room_id") or 0),
            live_session_id=str(state.get("live_session_id") or ""),
            user_id=int(state.get("user_id") or 0),
            risk_type=RiskType(state.get("risk_type") or RiskType.NORMAL.value),
            probability=float(state.get("probability") or 0.0),
            severity=state.get("severity") or "LOW",
            reason=str(state.get("reason") or ""),
            evidence=list(state.get("evidence") or []),
            recommended_action=RecommendedAction(
                state.get("recommended_action") or RecommendedAction.WATCH.value
            ),
            status=ReviewStatus.PENDING,
            created_at=now_ms(),
        )
        stored = await self._repository.upsert_pending(review)
        return {"review": stored.model_dump(mode="json"), "review_id": stored.review_id}


def _features_of(state: UserRiskState) -> BehaviorFeatures:
    """把 state 里的特征字段还原成 BehaviorFeatures。"""
    return BehaviorFeatures(
        message_count=int(state.get("message_count") or 0),
        messages_per_minute=float(state.get("messages_per_minute") or 0.0),
        duplicate_count=int(state.get("duplicate_count") or 0),
        repeat_ratio=float(state.get("repeat_ratio") or 0.0),
        similar_message_ratio=float(state.get("similar_message_ratio") or 0.0),
        same_message_max_repeat=int(state.get("same_message_max_repeat") or 0),
        mention_frequency=float(state.get("mention_frequency") or 0.0),
    )
