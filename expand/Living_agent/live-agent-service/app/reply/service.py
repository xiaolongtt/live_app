"""弹幕自动回复服务：会话键构造 + 图调用 + 结果组装。

职责边界很窄：**只负责「给这条弹幕一个回复」**。事件应不应该分发给别的
消费方（例如 Host Copilot），由 :class:`app.events.dispatcher.EventDispatcher` 决定。
"""

from __future__ import annotations

import logging

from app.events.keys import build_session_key
from app.events.models import LiveEvent
from app.reply.graph import ReplyGraph
from app.reply.schemas import ReplyResult

logger = logging.getLogger(__name__)


class ReplyExecutionError(Exception):
    """回复图意外失败时抛出。"""


class ReplyService:
    """把一个已校验的 LiveEvent 跑过回复图，并返回统一结果。"""

    def __init__(self, graph: ReplyGraph) -> None:
        self._graph = graph

    async def handle(self, event: LiveEvent) -> ReplyResult:
        thread_id = build_session_key(event.room_id, event.live_session_id)

        logger.info(
            "received event: event_id=%s event_type=%s room_id=%s live_session_id=%s thread_id=%s",
            event.event_id,
            event.event_type.value,
            event.room_id,
            event.live_session_id,
            thread_id,
        )

        try:
            final_state = await self._graph.run(event, thread_id=thread_id)
        except Exception as exc:
            logger.exception(
                "reply graph failed: event_id=%s event_type=%s room_id=%s live_session_id=%s",
                event.event_id,
                event.event_type.value,
                event.room_id,
                event.live_session_id,
            )
            raise ReplyExecutionError("reply graph execution failed") from exc

        processed = bool(final_state.get("should_process", False))
        response = final_state.get("response")

        logger.info(
            "event finished: event_id=%s event_type=%s room_id=%s live_session_id=%s processed=%s",
            event.event_id,
            event.event_type.value,
            event.room_id,
            event.live_session_id,
            processed,
        )

        return ReplyResult(
            success=True,
            event_id=event.event_id,
            processed=processed,
            response=response,
            thread_id=thread_id,
        )
