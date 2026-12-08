"""消息缓冲区：房间级（群体）与用户级（个体）两类，均按 key 隔离。"""

from app.buffer.base import (
    BufferedMessage,
    MessageBuffer,
    UserBehaviorBuffer,
)
from app.buffer.room_buffer import InMemoryMessageBuffer
from app.buffer.user_buffer import InMemoryUserBehaviorBuffer

__all__ = [
    "BufferedMessage",
    "InMemoryMessageBuffer",
    "InMemoryUserBehaviorBuffer",
    "MessageBuffer",
    "UserBehaviorBuffer",
]
