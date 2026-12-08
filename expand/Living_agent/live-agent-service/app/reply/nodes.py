"""弹幕自动回复图的节点实现。

全部节点都是纯 Python，不调用 LLM，因此没有 API Key 也能运行。
"""

from __future__ import annotations

import logging
from typing import Any

from app.events.filter import extract_danmaku_content, should_process_event
from app.reply.state import ReplyState

logger = logging.getLogger(__name__)

_GREETING_MARKERS: tuple[str, ...] = ("你好", "您好", "hello", "hi", "在吗")

_GREETING_REPLY = "你好，我是 LiveAgent 直播助手。"
_PLACEHOLDER_REPLY = "我已经收到你的直播问题，后续会通过直播上下文和 Tool 获取答案。"


def normalize_event(state: ReplyState) -> dict[str, Any]:
    """从原始 LiveEvent 中提取下游节点所需的字段。

    纯 Python——不调用 LLM。通过把 ``event`` 拍平为标量状态字段，
    让 Graph 的其余部分与传输层模型解耦。
    """
    event: Any = state["event"]
    return {
        "event_type": event.event_type.value,
        "room_id": event.room_id,
        "live_session_id": event.live_session_id,
        "user_id": event.user_id,
        "metadata": {},
    }


def filter_event(state: ReplyState) -> dict[str, Any]:
    """使用纯 Python 过滤器设置 ``should_process``。

    只有提到 @AI/@助手 或提问的 DANMAKU 才会通过。
    """
    event: Any = state["event"]
    should_process = should_process_event(event)
    if not should_process:
        logger.info(
            "event ignored by filter: event_id=%s event_type=%s room_id=%s",
            event.event_id,
            event.event_type.value,
            event.room_id,
        )
    return {"should_process": should_process}


def process_danmaku(state: ReplyState) -> dict[str, Any]:
    """为 DANMAKU 生成确定性回复。

    FUTURE：这里可以替换为真正的 LLM 节点——先做意图分类，再用通过
    Tool 获取的直播上下文作答。
    """
    event: Any = state["event"]
    content = extract_danmaku_content(event) or ""
    return {"response": _build_danmaku_response(content)}


def ignore_event(state: ReplyState) -> dict[str, Any]:
    """显式把被过滤掉的事件标记为未作答。"""
    return {"response": None}


def _build_danmaku_response(content: str) -> str:
    """当前使用的最小确定性回复。"""
    normalized = content.strip().lower()
    if any(marker in normalized for marker in _GREETING_MARKERS):
        return _GREETING_REPLY
    return _PLACEHOLDER_REPLY
