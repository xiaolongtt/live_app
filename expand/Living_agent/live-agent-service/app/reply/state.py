"""弹幕自动回复图的状态定义。

这是**单条事件**在回复图中的工作状态，不是数据库，也不保存整场直播历史。
"""

from __future__ import annotations

from typing import Any, TypedDict

from app.events.models import LiveEvent


class ReplyState(TypedDict, total=False):
    """单条弹幕事件在图节点间共享的状态。

    ``total=False`` 让每个字段可选，节点只需返回自己负责的那部分（局部更新）。
    """

    # 贯穿流水线的原始输入。
    event: LiveEvent

    # 由 ``normalize_event`` 归一化得到的字段。
    event_type: str
    room_id: int
    live_session_id: str
    user_id: int | None

    # 由 ``filter_event`` 设置的决策。
    should_process: bool

    # 预留：意图分类结果。
    intent: str | None

    # 最终回复文本，由 ``process_danmaku`` 设置（被忽略时为 None）。
    response: str | None

    # 预留用于少量单次运行标注（如耗时、来源等）。
    metadata: dict[str, Any]
