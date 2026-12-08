"""Room Batch 分析器：LLM 结构化输出 + 纯 Python 启发式兜底。

对应需求文档的关键约束：

- 第 19 / 26 节：LLM 必须使用 **Structured Output**（``with_structured_output``），
  禁止 ``json.loads(llm_text)`` 手工猜 JSON；
- 第 35 节：LLM 失败（超时 / 限流 / 解析失败）**不能影响服务可用性**，
  必须降级到启发式分析并记录 error；
- 第 26 节：一个 Batch 只调用**一次** LLM；
- 第 40 节：即使没有任何 API Key，全部测试也必须通过。

因此本模块提供两个实现，并把它们组合起来：

    HeuristicAnalyzer  纯 Python，可解释、结果稳定，是默认实现与唯一兜底
    LLMAnalyzer        基于共享 LLM Provider，走 Structured Output
    FallbackAnalyzer   先试 LLM，失败则降级到启发式
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Any, Protocol

from app.analysis.prompts import SYSTEM_PROMPT, build_user_prompt
from app.analysis.schemas import (
    AlertType,
    BatchAnalysis,
    HotQuestion,
    HotTopic,
    RoomAlert,
    Severity,
)
from app.config.settings import Settings
from app.llm.provider import build_chat_model

logger = logging.getLogger(__name__)


class BatchAnalyzer(Protocol):
    """分析器协议：输入一批弹幕，输出结构化分析结果。"""

    used_llm: bool

    async def analyze(self, messages: list[str]) -> BatchAnalysis:
        """分析一批消息。"""
        ...


# ===========================================================================
# 启发式分析器（纯 Python）
# ===========================================================================

# --- 问句识别与聚类 -------------------------------------------------------

_QUESTION_MARKS = ("?", "？")
_QUESTION_WORDS = (
    "什么", "几点", "几时", "何时", "怎么", "为什么", "为啥", "吗", "多少",
    "哪个", "哪儿", "哪里", "如何", "能不能", "可不可以", "是不是", "有没有",
    "多久", "啥", "求", "请问", "告诉",
)

# 聚类时剔除的疑问词 / 语气词 / 无区分度的词，剩下的即「问题核心」
_QUESTION_STOPWORDS = (
    "主播", "什么时候", "时候", "几点", "几时", "何时", "怎么", "为什么", "为啥",
    "有没有", "可不可以", "能不能", "是不是", "请问", "告诉", "知道", "开始",
    "今天", "现在", "刚才", "一下", "大家", "各位", "多少", "哪个", "哪儿",
    "哪里", "如何", "多久", "这个", "那个", "吗", "呢", "啊", "呀", "吧",
    "的", "了", "是", "有", "没", "我", "你", "他", "会", "要", "还", "就",
    "在", "啥", "求", "问",
)
_QUESTION_STOPWORDS_SORTED = tuple(sorted(_QUESTION_STOPWORDS, key=len, reverse=True))

# --- 话题抽取 -------------------------------------------------------------

_TOPIC_STOPWORDS = (
    "不错", "好看", "厉害", "牛逼", "真的", "感觉", "觉得", "就是", "可以",
    "什么", "多少", "怎么", "为什么", "时候", "几点", "这个", "那个", "现在",
    "今天", "大家", "各位", "主播", "请问", "一下", "很好", "太好", "真好",
    "真", "好", "很", "太", "钱", "吗", "呢", "的", "了", "是", "有", "在",
    "我", "你", "他",
)
_TOPIC_STOPWORDS_SORTED = tuple(sorted(_TOPIC_STOPWORDS, key=len, reverse=True))

# --- 告警 -----------------------------------------------------------------

_ALERT_KEYWORDS: dict[AlertType, tuple[str, ...]] = {
    AlertType.AUDIO_ISSUE: (
        "声音", "麦克风", "麦克", "听不清", "听不到", "没声", "断音",
        "杂音", "电流", "回音", "音量", "音画",
    ),
    AlertType.VIDEO_ISSUE: ("黑屏", "花屏", "没画面", "画面", "看不清", "屏幕"),
    AlertType.NETWORK_ISSUE: ("卡", "卡顿", "延迟", "转圈", "掉线", "断流", "加载"),
    AlertType.PRIVACY_RISK: (
        "手机号", "身份证", "地址", "露", "泄露", "暴露", "隐私", "真名", "住址", "微信号",
    ),
    AlertType.MASS_COMPLAINT: ("退钱", "骗子", "举报", "投诉", "差评", "退款"),
}

# 严重性优先的类型：即使只有 1 条也可能是 HIGH（第 43 节原则 5：高频 ≠ 重要）
_SEVERE_TYPES = frozenset({AlertType.PRIVACY_RISK})

_ALERT_MIN_COUNT = 3  # 频次类告警的最低条数：单条「好卡」不告警
_ALERT_HIGH_COUNT = 10  # 达到该条数直接 HIGH

_ALERT_MESSAGES: dict[AlertType, str] = {
    AlertType.AUDIO_ISSUE: "{count} 位观众反馈声音异常，建议检查麦克风音量。",
    AlertType.VIDEO_ISSUE: "{count} 位观众反馈画面异常，建议检查推流画面。",
    AlertType.NETWORK_ISSUE: "{count} 位观众反馈卡顿或延迟，建议检查网络与推流状态。",
    AlertType.PRIVACY_RISK: "有观众提醒画面可能暴露了个人隐私信息，建议立即检查。",
    AlertType.MASS_COMPLAINT: "{count} 位观众表达了不满或投诉，建议及时回应。",
    AlertType.OTHER_IMPORTANT: "观众反馈中出现了需要关注的异常信息。",
}

_ALERT_ACTIONS: dict[AlertType, str] = {
    AlertType.AUDIO_ISSUE: "检查麦克风音量",
    AlertType.VIDEO_ISSUE: "检查推流画面",
    AlertType.NETWORK_ISSUE: "检查网络与推流状态",
    AlertType.PRIVACY_RISK: "检查画面是否暴露隐私",
    AlertType.MASS_COMPLAINT: "回应观众投诉",
    AlertType.OTHER_IMPORTANT: "关注观众反馈的异常",
}

_SEVERITY_ORDER = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}

_PUNCTUATION_ONLY = re.compile(r"\W+")

# 每个问题最多保留几条原始表述
_MAX_QUESTION_EXAMPLES = 3


def _strip_punctuation(text: str) -> str:
    return _PUNCTUATION_ONLY.sub("", text)


def is_question(text: str) -> bool:
    """判断一条弹幕是否是「观众问题」（需求文档 FR-03）。"""
    if any(mark in text for mark in _QUESTION_MARKS):
        return True
    return any(word in text for word in _QUESTION_WORDS)


def question_key(text: str) -> str:
    """抽取问题的「核心」，用于把语义相近的问题归并到一起。

    做法是去掉疑问词、语气词与无区分度的词，例如：

        什么时候抽奖？  → 抽奖
        主播几点抽奖？  → 抽奖
        抽奖啥时候开始？→ 抽奖

    这不是语义理解，而是**可解释、结果稳定**的轻量归并；真正的语义聚合
    交给 LLM（FR-04 允许 MVP 用一次 LLM 完成识别与聚类）。
    """
    cleaned = _strip_punctuation(text)
    for word in _QUESTION_STOPWORDS_SORTED:
        cleaned = cleaned.replace(word, "")
    # 整句都是疑问词/语气词时，退回原文，避免所有这类问题被归成同一簇
    return cleaned or _strip_punctuation(text)


def _question_priority(count: int) -> Severity:
    if count >= 20:
        return Severity.HIGH
    if count >= 5:
        return Severity.MEDIUM
    return Severity.LOW


def _alert_level(alert_type: AlertType, count: int) -> Severity | None:
    """综合 Frequency 与 Severity 决定告警等级；不足阈值返回 None（FR-10）。"""
    if count <= 0:
        return None
    if alert_type in _SEVERE_TYPES:
        return Severity.HIGH
    if count >= _ALERT_HIGH_COUNT:
        return Severity.HIGH
    if count >= _ALERT_MIN_COUNT:
        return Severity.MEDIUM
    return None


def has_critical_signal(messages: list[str]) -> bool:
    """批次中是否含「即使只有一两条也必须立刻处理」的高危信号。

    目前指隐私 / 风险类关键词（如「手机号露出来了」）。这类信号不能因为整个
    批次消息数少就被 ``min_messages`` 挡在分析之外——这正是第 43 节原则 5
    「高频 ≠ 重要」的直接体现。
    """
    return any(
        any(keyword in message for keyword in _ALERT_KEYWORDS[alert_type])
        for message in messages
        for alert_type in _SEVERE_TYPES
    )


class HeuristicAnalyzer:
    """纯 Python 分析器：无需 LLM / 网络，结果可解释且稳定。

    它既是「未配置 LLM」时的默认实现，也是 LLM 失败时的唯一兜底，
    因此必须能独立满足需求文档第 40 节的各项测试。
    """

    used_llm = False
    name = "heuristic"

    def __init__(self, *, top_questions: int = 5, top_topics: int = 5) -> None:
        self._top_questions = top_questions
        self._top_topics = top_topics

    async def analyze(self, messages: list[str]) -> BatchAnalysis:
        if not messages:
            return BatchAnalysis()
        questions = self._cluster_questions(messages)
        topics = self._extract_topics(messages)
        alerts = self._detect_alerts(messages)
        return BatchAnalysis(
            hot_questions=questions,
            hot_topics=topics,
            alerts=alerts,
            suggestion=self._build_suggestion(questions, alerts),
        )

    # -- 高频问题 ----------------------------------------------------------

    def _cluster_questions(self, messages: list[str]) -> list[HotQuestion]:
        clusters: dict[str, list[str]] = {}
        for message in messages:
            if not is_question(message):
                continue
            clusters.setdefault(question_key(message), []).append(message)

        questions = [
            HotQuestion(
                question=examples[0],  # 首次出现的表述作为代表，结果稳定
                count=len(examples),
                priority=_question_priority(len(examples)),
                examples=_distinct(examples)[:_MAX_QUESTION_EXAMPLES],
            )
            for examples in clusters.values()
        ]
        questions.sort(key=lambda item: (-item.count, item.question))
        return questions[: self._top_questions]

    # -- 热门话题 ----------------------------------------------------------

    def _extract_topics(self, messages: list[str]) -> list[HotTopic]:
        support: Counter[str] = Counter()
        for message in messages:
            text = _strip_punctuation(message)
            for word in _TOPIC_STOPWORDS_SORTED:
                text = text.replace(word, "")
            grams: set[str] = set()
            for size in (2, 3, 4):
                for start in range(len(text) - size + 1):
                    gram = text[start : start + size]
                    if gram.isdigit() or not gram.isalnum():
                        continue
                    grams.add(gram)
            support.update(grams)

        repeated = {gram: count for gram, count in support.items() if count >= 2}
        repeated = self._drop_dominated(repeated)

        total = max(1, len(messages))
        ranked = sorted(repeated.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
        return [
            HotTopic(
                topic=gram,
                score=round(min(1.0, count / total), 2),
                message_count=count,
            )
            for gram, count in ranked[: self._top_topics]
        ]

    @staticmethod
    def _drop_dominated(candidates: dict[str, int]) -> dict[str, int]:
        """若短词被同样热度的长词完全包含，则丢弃短词（话题去重，FR-08）。"""
        result: dict[str, int] = {}
        for gram, count in candidates.items():
            dominated = any(
                other != gram
                and len(other) > len(gram)
                and count <= other_count
                and gram in other
                for other, other_count in candidates.items()
            )
            if not dominated:
                result[gram] = count
        return result

    # -- 告警 --------------------------------------------------------------

    def _detect_alerts(self, messages: list[str]) -> list[RoomAlert]:
        alerts: list[RoomAlert] = []
        for alert_type, keywords in _ALERT_KEYWORDS.items():
            count = sum(1 for message in messages if any(k in message for k in keywords))
            level = _alert_level(alert_type, count)
            if level is None:
                continue
            template = _ALERT_MESSAGES[alert_type]
            alerts.append(
                RoomAlert(
                    type=alert_type,
                    level=level,
                    count=count,
                    message=template.format(count=count),
                )
            )
        alerts.sort(key=lambda item: (_SEVERITY_ORDER[item.level], -item.count))
        return alerts

    # -- 建议 --------------------------------------------------------------

    def _build_suggestion(
        self, questions: list[HotQuestion], alerts: list[RoomAlert]
    ) -> str | None:
        """生成一句简短、可行动的主播建议；没有明显建议时返回 None。

        最多两个重点（需求文档第 13 节）。
        """
        actions: list[str] = []
        if alerts:
            actions.append(_ALERT_ACTIONS.get(alerts[0].type, "关注观众反馈的异常"))
        top_question = next((item for item in questions if item.count >= 2), None)
        if top_question is not None:
            actions.append(f"说明「{top_question.question}」")

        if not actions:
            return None
        if len(actions) == 1:
            return f"建议{actions[0]}。"
        return f"建议先{actions[0]}，再{actions[1]}。"


def _distinct(items: list[str]) -> list[str]:
    """按首次出现顺序去重（用于 examples）。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


# ===========================================================================
# LLM 分析器（Structured Output）
# ===========================================================================


class LLMAnalyzer:
    """基于 LangChain ``with_structured_output`` 的分析器。

    模型实例由 :func:`app.llm.provider.build_chat_model` 提供；构造时不会发起
    任何网络调用，失败会被 :class:`FallbackAnalyzer` 兜住。
    """

    name = "llm"

    def __init__(self, model: Any) -> None:
        self._model = model
        self._chain: Any = None
        self.used_llm = False

    def _ensure_chain(self) -> Any:
        if self._chain is None:
            self._chain = self._model.with_structured_output(BatchAnalysis)
        return self._chain

    async def analyze(self, messages: list[str]) -> BatchAnalysis:
        from langchain_core.messages import HumanMessage, SystemMessage

        chain = self._ensure_chain()
        prompt = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(content=build_user_prompt(messages)),
        ]
        result = await chain.ainvoke(prompt)
        self.used_llm = True
        if isinstance(result, BatchAnalysis):
            return result
        return BatchAnalysis.model_validate(result)


# ===========================================================================
# 降级包装
# ===========================================================================


class FallbackAnalyzer:
    """先尝试主分析器（LLM），失败则降级到备用分析器（启发式）。

    Room 分析是**旁路能力**：LLM 超时 / 限流 / 结构化输出解析失败
    都不允许打穿服务，更不允许影响弹幕接收主流程（需求文档第 35 节）。
    """

    name = "llm+fallback"

    def __init__(self, *, primary: BatchAnalyzer, fallback: BatchAnalyzer) -> None:
        self._primary = primary
        self._fallback = fallback
        self.used_llm = False

    async def analyze(self, messages: list[str]) -> BatchAnalysis:
        try:
            result = await self._primary.analyze(messages)
        except Exception:
            logger.exception("LLM 分析失败，降级为启发式分析（message_count=%s）", len(messages))
            self.used_llm = False
            return await self._fallback.analyze(messages)
        self.used_llm = True
        return result


# ===========================================================================
# 工厂
# ===========================================================================


def build_analyzer(settings: Settings) -> BatchAnalyzer:
    """按配置装配 Room 分析器。

    - 未配置 ``OPENAI_API_KEY``（或未安装 langchain-openai）：直接用启发式分析器；
    - 正常情况：LLM 分析器 + 启发式兜底。
    """
    heuristic = HeuristicAnalyzer(
        top_questions=settings.copilot_top_questions,
        top_topics=settings.copilot_top_topics,
    )
    model = build_chat_model(settings)
    if model is None:
        return heuristic
    return FallbackAnalyzer(primary=LLMAnalyzer(model), fallback=heuristic)
