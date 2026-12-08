"""用户行为风险服务：User Buffer 编排 + 规则预筛 + Graph 调用 + 审核任务管理。

对应需求文档的数据流（第 5 节）中右侧这条支路：

    弹幕 → User Behavior Buffer → 可疑用户? → UserRiskGraph → 风险概率
         → 超过主播阈值? → ModerationReview → 管理员

三条铁律：

1. **规则优先**：只有命中可疑规则的用户才会进入 AI 分析，不浪费 LLM 调用；
2. **只生成审核任务，不执行处罚**（第 23 节）；
3. **LLM 失败不影响直播**：失败就不判，绝不因为模型异常而误伤用户（第 35 节）。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from app.analysis.schemas import Severity
from app.buffer.base import BufferedMessage, UserBehaviorBuffer
from app.buffer.user_buffer import InMemoryUserBehaviorBuffer
from app.config.settings import Settings
from app.events.filter import extract_danmaku_content
from app.events.keys import build_user_key
from app.events.models import EventType, LiveEvent
from app.moderation.analyzer import build_user_risk_analyzer
from app.moderation.graph import UserRiskGraph
from app.moderation.nodes import UserRiskNodes, now_ms
from app.moderation.repository import (
    InMemoryModerationReviewRepository,
    ModerationReviewRepository,
)
from app.moderation.rules import calculate_behavior_features, detect_rule_trigger
from app.moderation.schemas import (
    BehaviorFeatures,
    ModerationReview,
    RecommendedAction,
    ReviewStatus,
    RiskType,
    UserRiskResult,
)
from app.moderation.state import UserRiskState

logger = logging.getLogger(__name__)


class ModerationService:
    """用户行为风险检测服务。"""

    def __init__(
        self,
        *,
        graph: UserRiskGraph,
        repository: ModerationReviewRepository,
        buffer: UserBehaviorBuffer,
        settings: Settings,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self._graph = graph
        self._repository = repository
        self._buffer = buffer
        self._settings = settings
        self._clock = clock
        # user_key -> 上次分析时刻（毫秒），用于冷却，避免同一窗口反复调用 LLM
        self._last_analysis_at: dict[str, int] = {}

    # ------------------------------------------------------------------
    # 写入侧：接收弹幕
    # ------------------------------------------------------------------

    async def ingest_event(self, event: LiveEvent) -> ModerationReview | None:
        """把弹幕写入该用户的行为窗口；命中可疑规则时触发一次风险分析。

        返回本次新创建 / 刷新的审核任务；未触发或未达阈值时返回 ``None``。
        """
        if event.event_type is not EventType.DANMAKU or event.user_id is None:
            return None
        content = extract_danmaku_content(event)
        if content is None:
            return None

        current = self._clock()
        user_key = build_user_key(event.room_id, event.live_session_id, event.user_id)
        accepted = await self._buffer.append(
            user_key,
            BufferedMessage(
                event_id=event.event_id,
                content=content,
                # 用「系统接收时刻」而非上游 event.timestamp 记账：
                # 行为窗口是「最近 N 秒收到的行为」，而上游时间戳可能有偏差
                # （时区、重试、离线补发），会让窗口过滤把消息全部滤掉。
                timestamp=current,
                user_id=event.user_id,
            ),
        )
        if not accepted:
            logger.info(
                "Moderation 忽略重复事件：event_id=%s user_id=%s", event.event_id, event.user_id
            )
            return None

        window = await self._buffer.get_recent_messages(
            user_key,
            max_messages=self._settings.user_behavior_max_messages,
            window_seconds=self._settings.user_behavior_window_seconds,
            now=current,
        )
        messages = [item.content for item in window]

        features = calculate_behavior_features(
            messages, window_seconds=self._settings.user_behavior_window_seconds
        )
        if not detect_rule_trigger(features, self._settings):
            return None

        # 冷却：同一用户的同一个行为窗口内最多分析一次
        last = self._last_analysis_at.get(user_key)
        if last is not None and (current - last) < self._settings.user_behavior_window_seconds * 1000:
            return None
        self._last_analysis_at[user_key] = current

        final_state = await self._run_graph(
            event.room_id,
            event.live_session_id,
            event.user_id,
            messages,
            threshold=self._settings.moderation_ai_threshold,
        )
        self._log_analysis(
            event.room_id,
            event.live_session_id,
            event.user_id,
            final_state,
            features,
        )
        return _review_of(final_state)

    # ------------------------------------------------------------------
    # 分析侧（Debug / 联调）
    # ------------------------------------------------------------------

    async def analyze_user(
        self,
        room_id: int,
        live_session_id: str,
        user_id: int,
        messages: list[str],
        *,
        threshold: float | None = None,
    ) -> UserRiskResult:
        """直接分析某个用户的一批发言，并把链路完整摊开返回。"""
        effective_threshold = (
            self._settings.moderation_ai_threshold if threshold is None else threshold
        )
        final_state = await self._run_graph(
            room_id, live_session_id, user_id, messages, threshold=effective_threshold
        )
        features = _features_of(final_state)
        self._log_analysis(room_id, live_session_id, user_id, final_state, features)
        return _to_result(room_id, live_session_id, user_id, final_state, effective_threshold)

    # ------------------------------------------------------------------
    # 审核任务
    # ------------------------------------------------------------------

    async def list_reviews(self, room_id: int, live_session_id: str) -> list[ModerationReview]:
        """读取该场直播的全部审核任务（按创建时间倒序）。"""
        return await self._repository.list_by_session(room_id, live_session_id)

    async def get_review(self, review_id: str) -> ModerationReview | None:
        return await self._repository.get(review_id)

    async def decide(
        self,
        review_id: str,
        status: ReviewStatus,
        note: str | None = None,
    ) -> ModerationReview | None:
        """记录管理员决策（批准 / 忽略 / 继续观察）。

        第二阶段**只记录决策**，不真正执行禁言——`mute_user()` Tool 留到后续接 Java。
        """
        updated = await self._repository.update_status(review_id, status, note)
        if updated is not None:
            logger.info(
                "moderation decision: review_id=%s user_id=%s status=%s",
                review_id,
                updated.user_id,
                status.value,
            )
        return updated

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    async def _run_graph(
        self,
        room_id: int,
        live_session_id: str,
        user_id: int,
        messages: list[str],
        *,
        threshold: float,
    ) -> UserRiskState | dict[str, Any]:
        initial_state: UserRiskState = {
            "room_id": room_id,
            "live_session_id": live_session_id,
            "user_id": user_id,
            "messages": list(messages),
            "threshold": threshold,
        }
        try:
            return await self._graph.run(initial_state)
        except Exception:
            # 风险流水线异常：不判、不处罚，只记录
            logger.exception(
                "UserRiskGraph 执行失败：room_id=%s live_session_id=%s user_id=%s",
                room_id,
                live_session_id,
                user_id,
            )
            return {}

    def _log_analysis(
        self,
        room_id: int,
        live_session_id: str,
        user_id: int,
        final_state: UserRiskState | dict[str, Any],
        features: BehaviorFeatures,
    ) -> None:
        """按需求文档第 39 节记录 User Risk 日志（不打印完整聊天内容）。"""
        logger.info(
            "user risk analysis: room_id=%s session_id=%s user_id=%s message_count=%s "
            "rule_trigger=%s risk_type=%s risk_probability=%s requires_review=%s llm_used=%s error=%s",
            room_id,
            live_session_id,
            user_id,
            features.message_count,
            final_state.get("rule_trigger"),
            final_state.get("risk_type"),
            final_state.get("probability"),
            final_state.get("requires_review", False),
            final_state.get("llm_used", False),
            final_state.get("error"),
        )


def _features_of(final_state: UserRiskState | dict[str, Any]) -> BehaviorFeatures:
    return BehaviorFeatures(
        message_count=int(final_state.get("message_count") or 0),
        messages_per_minute=float(final_state.get("messages_per_minute") or 0.0),
        duplicate_count=int(final_state.get("duplicate_count") or 0),
        repeat_ratio=float(final_state.get("repeat_ratio") or 0.0),
        similar_message_ratio=float(final_state.get("similar_message_ratio") or 0.0),
        same_message_max_repeat=int(final_state.get("same_message_max_repeat") or 0),
        mention_frequency=float(final_state.get("mention_frequency") or 0.0),
    )


def _review_of(final_state: UserRiskState | dict[str, Any]) -> ModerationReview | None:
    raw = final_state.get("review")
    if not raw:
        return None
    return ModerationReview.model_validate(raw)


def _to_result(
    room_id: int,
    live_session_id: str,
    user_id: int,
    final_state: UserRiskState | dict[str, Any],
    threshold: float,
) -> UserRiskResult:
    """把图产出还原成对外结果；未命中规则或分析失败时给出安全的 NORMAL。"""
    features = _features_of(final_state)
    error = final_state.get("error")
    risk_type_value = final_state.get("risk_type")

    if not risk_type_value:
        reason = (
            f"风险分析未完成：{error}"
            if error
            else "未命中行为规则预筛，未发现明显风险。"
        )
        return UserRiskResult(
            user_id=user_id,
            room_id=room_id,
            live_session_id=live_session_id,
            features=features,
            risk_type=RiskType.NORMAL,
            probability=0.0,
            severity=Severity.LOW,
            reason=reason,
            evidence=[],
            recommended_action=RecommendedAction.IGNORE,
            threshold=threshold,
            requires_review=False,
            review=None,
            error=error,
        )

    return UserRiskResult(
        user_id=user_id,
        room_id=room_id,
        live_session_id=live_session_id,
        features=features,
        risk_type=RiskType(risk_type_value),
        probability=float(final_state.get("probability") or 0.0),
        severity=final_state.get("severity") or Severity.LOW,
        reason=str(final_state.get("reason") or ""),
        evidence=list(final_state.get("evidence") or []),
        recommended_action=RecommendedAction(
            final_state.get("recommended_action") or RecommendedAction.IGNORE.value
        ),
        threshold=threshold,
        requires_review=bool(final_state.get("requires_review", False)),
        review=_review_of(final_state),
        error=error,
    )


def build_moderation_service(
    settings: Settings, *, clock: Callable[[], int] = now_ms
) -> ModerationService:
    """按配置装配一个可直接使用的 ModerationService。"""
    repository = InMemoryModerationReviewRepository()
    nodes = UserRiskNodes(
        build_user_risk_analyzer(settings),
        repository,
        settings=settings,
    )
    return ModerationService(
        graph=UserRiskGraph(nodes),
        repository=repository,
        buffer=InMemoryUserBehaviorBuffer(
            max_size=max(settings.user_behavior_max_messages * 2, 20)
        ),
        settings=settings,
        clock=clock,
    )


__all__ = ["ModerationService", "build_moderation_service"]
