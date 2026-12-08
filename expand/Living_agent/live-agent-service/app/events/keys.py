"""直播会话键。

一条直播流的唯一标识是「房间 + 场次」而不是仅仅房间号：同一个直播间
每天可能开播多次，每一次直播都应该拥有独立的缓冲区与分析上下文。

    room:{room_id}:session:{live_session_id}

这个键被三处共用，因此单独抽成一个模块，避免格式在多处重复：

1. 弹幕自动回复图 —— 作为 LangGraph 的 ``thread_id``；
2. 消息缓冲区 —— 作为按房间/场次隔离的 key；
3. Host Copilot —— 作为「最新洞察」的缓存 key。
"""

from __future__ import annotations

_SESSION_KEY_TEMPLATE = "room:{room_id}:session:{live_session_id}"
_USER_KEY_TEMPLATE = "room:{room_id}:session:{live_session_id}:user:{user_id}"


def build_session_key(room_id: int, live_session_id: str) -> str:
    """构造会话键（同时用作 LangGraph 的 thread_id）。"""
    return _SESSION_KEY_TEMPLATE.format(room_id=room_id, live_session_id=live_session_id)


def build_user_key(room_id: int, live_session_id: str, user_id: int) -> str:
    """构造「某用户在某场直播中」的行为窗口键。

    行为分析的对象是**单个人**，因此键必须细到 user_id：
    绝不能把多个用户的消息合并成一个人的行为（需求文档第 36 节）。
    """
    return _USER_KEY_TEMPLATE.format(
        room_id=room_id,
        live_session_id=live_session_id,
        user_id=user_id,
    )
