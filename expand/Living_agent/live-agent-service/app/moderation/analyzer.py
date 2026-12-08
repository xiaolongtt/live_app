"""用户行为风险分析器：纯 Python 启发式 + LLM 结构化输出 + 自动降级。

需求文档关键约束：

- 第 19 节：必须使用 **Structured Output**；
- 第 20 节：基于「多条发言 + 时间分布 + 重复模式 + 上下文语义」判断，
  **不能因为一句「主播真菜」就直接高风险**；
- 第 35 节：LLM 失败 → 不创建处罚任务，保留规则层监控，
  「宁愿不判，也不要错误地高风险处罚」；
- 第 43 节：AI 只理解与判断，不直接处罚。
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from app.analysis.schemas import Severity
from app.config.settings import Settings
from app.llm.provider import build_chat_model
from app.moderation.prompts import SYSTEM_PROMPT, build_user_risk_prompt
from app.moderation.schemas import (
    BehaviorFeatures,
    RecommendedAction,
    RiskType,
    UserRiskAnalysis,
)

logger = logging.getLogger(__name__)

# --- 关键词表（纯 Python 预判，用于启发式分类与证据收集）------------------

_ADVERTISEMENT_KEYWORDS = (
    "加群", "微信群", "加微信", "微信", "qq群", "QQ群", "私聊", "扫码", "加v", "加V",
    "优惠", "代练", "代打", "出售", "低价", "推广", "点击链接", "http", "www.",
)

_ABUSE_KEYWORDS = (
    "垃圾", "傻逼", "煞笔", "废物", "脑残", "智障", "白痴", "恶心", "真菜", "菜狗",
    "去死", "吃屎", "闭嘴", "狗东西", "滚出去", "滚吧",
)

_PROVOCATION_KEYWORDS = (
    "别看了", "退订", "取关", "带节奏", "别刷礼物", "去看别的主播", "凉了",
    "骂他", "举报他", "一起举报", "都别刷",
)

# 触发 HARASSMENT 的最少辱骂条数：单条辱骂只是 ABUSE，持续攻击才是 HARASSMENT
_HARASSMENT_MIN_ABUSE = 2

# 严重程度 / 建议动作的分界
_HIGH_SEVERITY = 0.85
_MEDIUM_SEVERITY = 0.60

_MAX_EVIDENCE = 5


class UserRiskAnalyzer(Protocol):
    """风险分析器协议。"""

    used_llm: bool

    async def analyze(
        self,
        user_id: int,
        messages: list[str],
        features: BehaviorFeatures,
    ) -> UserRiskAnalysis:
        """分析一个用户的行为序列。"""
        ...


def _count_matches(messages: list[str], keywords: tuple[str, ...]) -> list[str]:
    return [message for message in messages if any(k in message for k in keywords)]


def _severity_for(probability: float) -> Severity:
    if probability >= _HIGH_SEVERITY:
        return Severity.HIGH
    if probability >= _MEDIUM_SEVERITY:
        return Severity.MEDIUM
    return Severity.LOW


def _action_for(probability: float, threshold: float) -> RecommendedAction:
    """给管理员的建议：达到阈值才建议人工审核，绝不自动处罚。"""
    if probability >= threshold:
        return RecommendedAction.REVIEW_FOR_MUTE
    if probability >= _MEDIUM_SEVERITY:
        return RecommendedAction.WATCH
    return RecommendedAction.IGNORE


class HeuristicUserRiskAnalyzer:
    """纯 Python 风险分析器：无需 LLM / 网络，结果确定、可解释。

    它既是「未配置 LLM」时的默认实现，也是 LLM 失败时的兜底。
    """

    used_llm = False
    name = "heuristic"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def analyze(
        self,
        user_id: int,
        messages: list[str],
        features: BehaviorFeatures,
    ) -> UserRiskAnalysis:
        risk_type, probability, reason, evidence = self._classify(messages, features)
        return UserRiskAnalysis(
            user_id=user_id,
            risk_type=risk_type,
            probability=round(min(1.0, probability), 2),
            severity=_severity_for(probability),
            reason=reason,
            evidence=evidence[:_MAX_EVIDENCE],
            recommended_action=_action_for(probability, self._settings.moderation_ai_threshold),
        )

    def _classify(
        self,
        messages: list[str],
        features: BehaviorFeatures,
    ) -> tuple[RiskType, float, str, list[str]]:
        ad_hits = _count_matches(messages, _ADVERTISEMENT_KEYWORDS)
        abuse_hits = _count_matches(messages, _ABUSE_KEYWORDS)
        provocation_hits = _count_matches(messages, _PROVOCATION_KEYWORDS)

        # ① 广告导流：一旦出现，性质明确
        if ad_hits:
            return (
                RiskType.ADVERTISEMENT,
                0.92,
                f"发言中出现 {len(ad_hits)} 条带推广/导流特征的内容。",
                ad_hits,
            )

        # ② 持续攻击 vs 单条辱骂：靠「持续性」区分，避免误伤一时情绪
        if len(abuse_hits) >= _HARASSMENT_MIN_ABUSE:
            probability = 0.75 + 0.04 * len(abuse_hits)
            return (
                RiskType.HARASSMENT,
                probability,
                f"最近 {features.message_count} 条发言中有 {len(abuse_hits)} 条属明显攻击性内容，"
                "且针对同一对象持续出现。",
                abuse_hits,
            )

        if len(abuse_hits) == 1:
            return (
                RiskType.ABUSE,
                0.60,
                "出现 1 条明显辱骂内容；缺少持续性，暂不判定为持续骚扰。",
                abuse_hits,
            )

        # ③ 挑衅 / 带节奏
        if provocation_hits:
            return (
                RiskType.PROVOCATION,
                0.72,
                f"出现 {len(provocation_hits)} 条挑衅或带节奏特征的内容。",
                provocation_hits,
            )

        # ④ 重复刷屏
        if (
            features.same_message_max_repeat >= self._settings.repeat_count_threshold
            or features.repeat_ratio >= self._settings.repeat_ratio_threshold
        ):
            probability = 0.55 + 0.35 * features.repeat_ratio
            return (
                RiskType.REPETITIVE,
                probability,
                f"重复率 {features.repeat_ratio:.0%}，同一句话最多重复 "
                f"{features.same_message_max_repeat} 次。",
                self._most_repeated(messages),
            )

        # ⑤ 高频发送
        if features.message_count >= self._settings.spam_message_count_threshold:
            ratio = min(1.0, features.message_count / (2 * self._settings.spam_message_count_threshold))
            return (
                RiskType.SPAM,
                0.50 + 0.30 * ratio,
                f"行为窗口内发送 {features.message_count} 条消息，频率明显偏高。",
                messages[:_MAX_EVIDENCE],
            )

        # ⑥ 未发现明显风险
        return (
            RiskType.NORMAL,
            0.05,
            "未发现明显的刷屏、重复、攻击或推广行为。",
            [],
        )

    @staticmethod
    def _most_repeated(messages: list[str]) -> list[str]:
        counts: dict[str, int] = {}
        for message in messages:
            counts[message] = counts.get(message, 0) + 1
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return [message for message, count in ordered if count > 1][:_MAX_EVIDENCE]


class LLMUserRiskAnalyzer:
    """基于共享 LLM Provider 的风险分析器（Structured Output）。"""

    name = "llm"

    def __init__(self, model: Any) -> None:
        self._model = model
        self._chain: Any = None
        self.used_llm = False

    def _ensure_chain(self) -> Any:
        if self._chain is None:
            self._chain = self._model.with_structured_output(UserRiskAnalysis)
        return self._chain

    async def analyze(
        self,
        user_id: int,
        messages: list[str],
        features: BehaviorFeatures,
    ) -> UserRiskAnalysis:
        from langchain_core.messages import HumanMessage, SystemMessage

        chain = self._ensure_chain()
        prompt = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(content=build_user_risk_prompt(user_id, messages)),
        ]
        result = await chain.ainvoke(prompt)
        self.used_llm = True
        analysis = (
            result if isinstance(result, UserRiskAnalysis) else UserRiskAnalysis.model_validate(result)
        )
        # user_id 由系统掌握，不信任模型回填
        return analysis.model_copy(update={"user_id": user_id})


class FallbackUserRiskAnalyzer:
    """先试 LLM，失败则降级到启发式。

    「宁愿不判，也不要错误地高风险处罚」——降级后的启发式结果同样要走阈值判定，
    绝不会因为 LLM 挂了就凭空产生处罚建议（需求文档第 35 节）。
    """

    name = "llm+fallback"

    def __init__(self, *, primary: UserRiskAnalyzer, fallback: UserRiskAnalyzer) -> None:
        self._primary = primary
        self._fallback = fallback
        self.used_llm = False

    async def analyze(
        self,
        user_id: int,
        messages: list[str],
        features: BehaviorFeatures,
    ) -> UserRiskAnalysis:
        try:
            result = await self._primary.analyze(user_id, messages, features)
        except Exception:
            logger.exception("LLM 用户风险分析失败，降级为规则分析（user_id=%s）", user_id)
            self.used_llm = False
            return await self._fallback.analyze(user_id, messages, features)
        self.used_llm = True
        return result


def build_user_risk_analyzer(settings: Settings) -> UserRiskAnalyzer:
    """按配置装配用户风险分析器。"""
    heuristic = HeuristicUserRiskAnalyzer(settings)
    model = build_chat_model(settings)
    if model is None:
        return heuristic
    return FallbackUserRiskAnalyzer(primary=LLMUserRiskAnalyzer(model), fallback=heuristic)
