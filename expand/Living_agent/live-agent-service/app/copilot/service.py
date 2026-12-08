"""Host Copilot 服务层：Buffer 编排 + 窗口触发 + Graph 调用 + 洞察缓存。

这是 Copilot 的「大脑接线处」，把四件事串起来：

    弹幕事件 → MessageBuffer（按 房间+场次 隔离）
             → 满足窗口条件 → Copilot Graph → HostInsight
             → 缓存最新结果，供主播后台读取

两种触发方式：

1. **自动**：``ingest_event`` 把弹幕写进 Buffer，达到「30 秒」或「100 条」时
   自动触发一次分析（需求文档 FR-02）；
2. **手动**：``analyze_messages`` 直接分析给定的一批弹幕（Debug API 使用）。

Host Copilot 是**旁路能力**：任何失败都只记录日志并返回空洞察，
绝不影响直播弹幕的接收主流程（需求文档第 20 节）。
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

from app.analysis.analyzer import build_analyzer
from app.buffer.base import BufferedMessage, MessageBuffer
from app.buffer.room_buffer import InMemoryMessageBuffer
from app.config.settings import Settings
from app.copilot.graph import HostCopilotGraph
from app.copilot.nodes import CopilotNodes, now_ms
from app.copilot.schemas import HostInsight
from app.copilot.state import HostCopilotState
from app.events.filter import extract_danmaku_content
from app.events.keys import build_session_key
from app.events.models import EventType, LiveEvent

logger = logging.getLogger(__name__)


class CopilotService:
    """Host Copilot 的编排服务。"""

    def __init__(
        self,
        *,
        graph: HostCopilotGraph,
        buffer: MessageBuffer,
        settings: Settings,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self._graph = graph
        self._buffer = buffer
        self._settings = settings
        self._clock = clock
        # session_key -> 上次分析时刻 / 当前窗口开始时刻（毫秒）
        self._last_analysis_at: dict[str, int] = {}
        self._window_started_at: dict[str, int] = {}
        # session_key -> 最新 HostInsight
        self._latest_insight: dict[str, HostInsight] = {}

    # ------------------------------------------------------------------
    # 写入侧：接收直播事件
    # ------------------------------------------------------------------

    async def ingest_event(self, event: LiveEvent) -> HostInsight | None:
        """把一条弹幕并入 Buffer；满足窗口条件时触发一次分析。

        返回本次新产生的 :class:`HostInsight`；未触发分析时返回 ``None``。
        """
        if event.event_type is not EventType.DANMAKU:
            return None
        content = extract_danmaku_content(event)
        if content is None:
            return None

        key = build_session_key(event.room_id, event.live_session_id)
        current = self._clock()
        accepted = await self._buffer.append(
            key,
            BufferedMessage(
                event_id=event.event_id,
                content=content,
                timestamp=event.timestamp or current,
                user_id=event.user_id,
            ),
        )
        if not accepted:
            logger.info(
                "Host Copilot 忽略重复事件：event_id=%s room_id=%s live_session_id=%s",
                event.event_id,
                event.room_id,
                event.live_session_id,
            )
            return None

        self._window_started_at.setdefault(key, current)
        if not await self._should_analyze(key, current):
            return None
        return await self._analyze_buffer(key, event.room_id, event.live_session_id, current)

    async def _should_analyze(self, key: str, current: int) -> bool:
        """窗口触发判断：消息数达到上限，或距上次分析已超过窗口时长。"""
        size = await self._buffer.size(key)
        if size <= 0:
            return False
        if size >= self._settings.copilot_max_messages:
            return True
        anchor = self._last_analysis_at.get(key, self._window_started_at.get(key, current))
        return (current - anchor) >= self._settings.copilot_window_seconds * 1000

    async def _analyze_buffer(
        self, key: str, room_id: int, live_session_id: str, current: int
    ) -> HostInsight:
        """取出当前窗口的弹幕并分析，随后清空 Buffer 并推进窗口。"""
        batch = await self._buffer.get_batch(
            key, max_messages=self._settings.copilot_max_messages
        )
        messages = [item.content for item in batch]
        window_start = batch[0].timestamp if batch else current
        window_end = batch[-1].timestamp if batch else current

        insight = await self.analyze_messages(
            room_id,
            live_session_id,
            messages,
            window_start=window_start,
            window_end=window_end,
        )

        await self._buffer.clear(key)
        self._last_analysis_at[key] = current
        self._window_started_at[key] = current
        return insight

    # ------------------------------------------------------------------
    # 分析侧
    # ------------------------------------------------------------------

    async def analyze_messages(
        self,
        room_id: int,
        live_session_id: str,
        messages: list[str],
        *,
        window_start: int | None = None,
        window_end: int | None = None,
    ) -> HostInsight:
        """直接分析一批消息，并把结果登记为「该房间+场次的最新洞察」。"""
        current = self._clock()
        key = build_session_key(room_id, live_session_id)
        initial_state: HostCopilotState = {
            "room_id": room_id,
            "live_session_id": live_session_id,
            "messages": list(messages),
            "batch_start": current if window_start is None else window_start,
            "batch_end": current if window_end is None else window_end,
        }

        started = time.perf_counter()
        try:
            final_state: HostCopilotState | dict[str, Any] = await self._graph.run(initial_state)
        except Exception:
            # 旁路能力：图执行异常也不能打穿调用方
            logger.exception(
                "Host Copilot 图执行失败，返回空洞察：room_id=%s live_session_id=%s",
                room_id,
                live_session_id,
            )
            final_state = {}
        duration_ms = int((time.perf_counter() - started) * 1000)

        insight = self._to_insight(room_id, live_session_id, initial_state, final_state)
        self._latest_insight[key] = insight

        logger.info(
            "copilot analysis done: room_id=%s live_session_id=%s batch_size=%s "
            "cleaned_batch_size=%s analysis_duration_ms=%s hot_question_count=%s "
            "hot_topic_count=%s alert_count=%s llm_used=%s error=%s",
            room_id,
            live_session_id,
            len(final_state.get("messages") or initial_state["messages"]),
            len(final_state.get("cleaned_messages") or []),
            duration_ms,
            len(insight.hot_questions),
            len(insight.hot_topics),
            len(insight.alerts),
            final_state.get("llm_used", False),
            final_state.get("error"),
        )
        return insight

    @staticmethod
    def _to_insight(
        room_id: int,
        live_session_id: str,
        initial_state: HostCopilotState,
        final_state: HostCopilotState | dict[str, Any],
    ) -> HostInsight:
        """把图产出的 dict 还原成 HostInsight；失败则退回空洞察。"""
        raw = final_state.get("insight")
        if raw:
            try:
                return HostInsight.model_validate(raw)
            except Exception:
                logger.exception(
                    "HostInsight 反序列化失败，返回空洞察：room_id=%s live_session_id=%s",
                    room_id,
                    live_session_id,
                )
        return HostInsight(
            room_id=room_id,
            live_session_id=live_session_id,
            window_start=int(initial_state.get("batch_start") or 0),
            window_end=int(initial_state.get("batch_end") or 0),
        )

    # ------------------------------------------------------------------
    # 读取侧
    # ------------------------------------------------------------------

    def get_latest(self, room_id: int, live_session_id: str) -> HostInsight | None:
        """读取该房间+场次的最新 HostInsight；从未分析过则返回 None。"""
        return self._latest_insight.get(build_session_key(room_id, live_session_id))


def build_copilot_service(
    settings: Settings, *, clock: Callable[[], int] = now_ms
) -> CopilotService:
    """按配置装配一个可直接使用的 CopilotService。"""
    analyzer = build_analyzer(settings)
    nodes = CopilotNodes(
        analyzer,
        min_messages=settings.copilot_min_messages,
        max_messages=settings.copilot_max_messages,
        top_questions=settings.copilot_top_questions,
        top_topics=settings.copilot_top_topics,
    )
    return CopilotService(
        graph=HostCopilotGraph(nodes),
        buffer=InMemoryMessageBuffer(max_size=settings.copilot_buffer_max_size),
        settings=settings,
        clock=clock,
    )
