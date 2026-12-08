"""弹幕自动回复图的条件边路由。

路由只把 state 映射到目标节点名，保持为极小的纯函数，便于扩展：
后续可增加 ``GIFT -> process_gift`` 之类的分支。
"""

from __future__ import annotations

from app.events.models import EventType
from app.reply.state import ReplyState

# 路由和图接线使用的节点名。
PROCESS_DANMAKU = "process_danmaku"
IGNORE_EVENT = "ignore_event"


def route_event(state: ReplyState) -> str:
    """在 ``filter_event`` 之后选择下一个节点。

    - 不可处理 -> ignore_event
    - DANMAKU 且可处理 -> process_danmaku
    - 其它 -> ignore_event
    """
    if not state.get("should_process", False):
        return IGNORE_EVENT

    event_type = state.get("event_type")
    if event_type == EventType.DANMAKU.value:
        return PROCESS_DANMAKU

    return IGNORE_EVENT
