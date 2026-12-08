"""Host Copilot 的 LangGraph 节点。

节点刻意保持「薄」：真正的分析逻辑在 :mod:`app.analysis.analyzer`，这里只负责
状态读写、Token 控制、失败兜底与结果聚合。依赖（analyzer / 阈值配置）通过
构造函数注入，便于测试时替换成「必然失败」的分析器来验证降级路径。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from app.analysis.analyzer import BatchAnalyzer, has_critical_signal
from app.analysis.filter import cheap_filter
from app.analysis.schemas import BatchAnalysis, HotQuestion, HotTopic, RoomAlert
from app.copilot.schemas import HostInsight
from app.copilot.state import HostCopilotState

logger = logging.getLogger(__name__)

# 单条弹幕最大字符数：超长消息截断，避免异常大消息把 Prompt 撑爆（需求文档第 22 节）
MAX_MESSAGE_CHARS = 500


def now_ms() -> int:
    """当前毫秒时间戳。"""
    return int(time.time() * 1000)


class CopilotNodes:
    """持有依赖的节点集合（LangGraph 节点就是可调用对象）。"""

    def __init__(
        self,
        analyzer: BatchAnalyzer,
        *,
        min_messages: int,
        max_messages: int,
        top_questions: int,
        top_topics: int,
    ) -> None:
        self._analyzer = analyzer
        self._min_messages = min_messages
        self._max_messages = max_messages
        self._top_questions = top_questions
        self._top_topics = top_topics

    # -- load_batch --------------------------------------------------------

    async def load_batch(self, state: HostCopilotState) -> dict[str, Any]:
        """规整本批消息并补齐窗口时间。

        同时完成 Token 控制：限制单批条数、截断超长消息、丢弃空消息。
        """
        raw = state.get("messages") or []
        messages: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                continue
            text = item.strip()
            if not text:
                continue
            if len(text) > MAX_MESSAGE_CHARS:
                text = text[:MAX_MESSAGE_CHARS]
            messages.append(text)
        if self._max_messages > 0:
            messages = messages[-self._max_messages :]

        current = now_ms()
        return {
            "messages": messages,
            "batch_start": state.get("batch_start") or current,
            "batch_end": state.get("batch_end") or current,
        }

    # -- preprocess_messages ----------------------------------------------

    async def preprocess_messages(self, state: HostCopilotState) -> dict[str, Any]:
        """Cheap Filter：纯 Python 过滤低价值弹幕，并判断是否达到分析阈值。

        除了消息数，还允许**高危信号突破阈值**：只有一条「主播手机号露出来了」
        也必须立刻进入分析，不能因为批次太小而被丢掉。
        """
        messages = state.get("messages") or []
        cleaned = cheap_filter(messages)
        return {
            "cleaned_messages": cleaned,
            "has_enough": len(cleaned) >= self._min_messages or has_critical_signal(cleaned),
        }

    # -- analyze_batch -----------------------------------------------------

    async def analyze_batch(self, state: HostCopilotState) -> dict[str, Any]:
        """调用分析器（一次 Batch 只调用一次 LLM），并做失败兜底。

        任何异常都不会向外抛：记录到 ``error``、返回空分析结果，
        ``build_host_insight`` 会据此产出空 Insight（需求文档第 20 节）。
        """
        messages = state.get("cleaned_messages") or []
        started = time.perf_counter()
        error: str | None = None
        try:
            analysis = await self._analyzer.analyze(messages)
            used_llm = bool(getattr(self._analyzer, "used_llm", False))
        except Exception as exc:  # 兜底捕获一切：旁路能力不允许把异常抛给主流程
            logger.exception(
                "Batch 分析失败，返回空结果：room_id=%s live_session_id=%s message_count=%s",
                state.get("room_id"),
                state.get("live_session_id"),
                len(messages),
            )
            analysis = BatchAnalysis()
            used_llm = False
            error = f"{type(exc).__name__}: {exc}"

        duration_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "analyze_batch 完成：room_id=%s live_session_id=%s message_count=%s "
            "analysis_duration_ms=%s used_llm=%s",
            state.get("room_id"),
            state.get("live_session_id"),
            len(messages),
            duration_ms,
            used_llm,
        )

        return {
            "hot_questions": [
                item.model_dump(mode="json")
                for item in analysis.hot_questions[: self._top_questions]
            ],
            "hot_topics": [
                item.model_dump(mode="json")
                for item in analysis.hot_topics[: self._top_topics]
            ],
            "alerts": [item.model_dump(mode="json") for item in analysis.alerts],
            "suggestion": analysis.suggestion,
            "llm_used": used_llm,
            "error": error,
        }

    # -- build_host_insight ------------------------------------------------

    async def build_host_insight(self, state: HostCopilotState) -> dict[str, Any]:
        """把 Questions / Topics / Alerts 聚合为最终的 HostInsight。

        消息不足（``has_enough=False``）时同样会走到这里，产出**空 Insight**，
        而不是报错，更不会编造问题（需求文档第 25 节 Test 7）。
        """
        insight = HostInsight(
            room_id=int(state.get("room_id") or 0),
            live_session_id=str(state.get("live_session_id") or ""),
            window_start=int(state.get("batch_start") or 0),
            window_end=int(state.get("batch_end") or 0),
            hot_questions=[
                HotQuestion.model_validate(item) for item in state.get("hot_questions") or []
            ][: self._top_questions],
            hot_topics=[
                HotTopic.model_validate(item) for item in state.get("hot_topics") or []
            ][: self._top_topics],
            alerts=[RoomAlert.model_validate(item) for item in state.get("alerts") or []],
            suggestion=state.get("suggestion"),
        )
        return {"insight": insight.model_dump(mode="json")}
