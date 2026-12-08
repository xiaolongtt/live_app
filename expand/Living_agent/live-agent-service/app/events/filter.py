"""纯 Python 事件过滤。

第一阶段只让 DANMAKU 事件进入 Agent，且仅在内容提到 ``@AI`` / ``@助手``
或看起来是问句时才进入。其余事件以低成本方式忽略，*不*调用 LLM。
"""

from __future__ import annotations

import logging

from app.events.models import EventType, LiveEvent

logger = logging.getLogger(__name__)

MENTION_TRIGGERS: tuple[str, ...] = ("@AI", "@助手")
QUESTION_MARKS: tuple[str, ...] = ("?", "？")


def extract_danmaku_content(event: LiveEvent) -> str | None:
    """返回 DANMAKU 文本内容，缺失或非法时返回 ``None``。

    缺失或非字符串的 ``content`` 由调用方视为「不可处理」而非抛异常，
    因此畸形事件永远不会导致 Graph 崩溃。
    """
    payload = event.payload or {}
    content = payload.get("content")
    if content is None:
        return None
    if not isinstance(content, str):
        return None
    return content


def should_process_event(event: LiveEvent) -> bool:
    """判断 ``event`` 在本阶段是否应进入 Agent。

    - 只有 ``DANMAKU`` 事件是候选，其余类型一律忽略。
    - 没有可用 ``content`` 的 DANMAKU 会被忽略（并记录告警）。
    - 提到 ``@AI`` / ``@助手`` 或包含问号（``?`` / ``？``）的弹幕文本被接受；
      像 ``666`` 这样的普通聊天被忽略。
    """
    if event.event_type != EventType.DANMAKU:
        return False

    content = extract_danmaku_content(event)
    if content is None:
        logger.warning(
            "DANMAKU event has no content; ignoring: event_id=%s room_id=%s",
            event.event_id,
            event.room_id,
        )
        return False

    text = content.strip()
    if not text:
        return False

    if any(trigger in text for trigger in MENTION_TRIGGERS):
        return True
    return bool(any(mark in text for mark in QUESTION_MARKS))
