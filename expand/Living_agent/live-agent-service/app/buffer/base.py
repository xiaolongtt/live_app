"""缓冲区抽象。

两类缓冲区，服务对象不同：

- :class:`MessageBuffer`（Room Message Buffer）——**群体**：按房间 + 场次暂存弹幕，
  供 Host Copilot 做批量洞察；
- :class:`UserBehaviorBuffer`——**个体**：按房间 + 场次 + 用户暂存该用户的发言，
  供风险检测分析「同一个用户一段时间内的多次行为」。

抽象必须独立：未来换成 Redis 时，Graph 与服务层代码不用改（需求文档第 33 节）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BufferedMessage:
    """缓冲区中的一条弹幕。"""

    event_id: str
    content: str
    timestamp: int  # 毫秒级时间戳
    user_id: int | None = None


class EventIdSet:
    """容量受限的「插入顺序集合」，用于 O(1) 判断 event_id 是否见过。

    内存版缓冲区的公共零件，抵御 MQ / HTTP 重试造成的重复计数（需求文档第 37 节）。
    """

    __slots__ = ("_capacity", "_items")

    def __init__(self, capacity: int) -> None:
        self._capacity = max(1, capacity)
        self._items: OrderedDict[str, None] = OrderedDict()

    def add(self, event_id: str) -> bool:
        """首次加入返回 True；已存在返回 False。"""
        if event_id in self._items:
            return False
        self._items[event_id] = None
        while len(self._items) > self._capacity:
            self._items.popitem(last=False)  # 淘汰最旧的记录
        return True


class MessageBuffer(ABC):
    """Room Message Buffer：按会话键隔离地暂存弹幕。

    ``thread_key`` 形如 ``room:{room_id}:session:{live_session_id}``。
    """

    @abstractmethod
    async def append(self, thread_key: str, message: BufferedMessage) -> bool:
        """写入一条消息；``event_id`` 重复时返回 ``False``。"""

    @abstractmethod
    async def get_batch(self, thread_key: str, *, max_messages: int) -> list[BufferedMessage]:
        """按写入顺序取出最多 ``max_messages`` 条消息（**不删除**）。"""

    @abstractmethod
    async def clear(self, thread_key: str) -> None:
        """清空该 thread 的消息队列（去重记录保留）。"""

    @abstractmethod
    async def size(self, thread_key: str) -> int:
        """返回该 thread 当前缓冲的消息数。"""


class UserBehaviorBuffer(ABC):
    """User Behavior Buffer：按「房间 + 场次 + 用户」隔离地暂存该用户的发言。

    ``user_key`` 形如 ``room:{room_id}:session:{sid}:user:{user_id}``。
    **绝不能把多个用户的消息合并到同一个 key 上**（需求文档第 36 节）。
    """

    @abstractmethod
    async def append(self, user_key: str, message: BufferedMessage) -> bool:
        """写入一条该用户的消息；``event_id`` 重复时返回 ``False``。"""

    @abstractmethod
    async def get_recent_messages(
        self,
        user_key: str,
        *,
        max_messages: int,
        window_seconds: int,
        now: int,
    ) -> list[BufferedMessage]:
        """取出该用户在「最近 window_seconds 秒」内的发言（最多 max_messages 条）。"""

    @abstractmethod
    async def clear(self, user_key: str) -> None:
        """清空该用户的行为窗口。"""
