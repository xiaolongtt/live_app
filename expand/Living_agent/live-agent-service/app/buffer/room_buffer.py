"""内存版 Room Message Buffer（开发 / 测试用）。

结构：

    messages: dict[thread_key, deque[BufferedMessage]]   消息队列（有容量上限）
    seen:     dict[thread_key, EventIdSet]               event_id 去重表

未来替换为 Redis 实现时，只需新增一个 :class:`~app.buffer.base.MessageBuffer`
子类，Copilot Graph 与服务层代码完全不用改。
"""

from __future__ import annotations

from collections import deque

from app.buffer.base import BufferedMessage, EventIdSet, MessageBuffer


class InMemoryMessageBuffer(MessageBuffer):
    """基于 ``dict`` + ``deque`` 的内存实现。

    - 按会话键隔离（房间 + 场次）；
    - 队列有容量上限，超限时丢弃最旧的消息，避免内存无限增长；
    - ``event_id`` 级去重，``clear()`` 不会重置去重表（重试仍会被挡住）。
    """

    def __init__(self, *, max_size: int = 500, dedup_capacity: int = 5000) -> None:
        self._max_size = max(1, max_size)
        self._dedup_capacity = max(1, dedup_capacity)
        self._messages: dict[str, deque[BufferedMessage]] = {}
        self._seen: dict[str, EventIdSet] = {}

    async def append(self, thread_key: str, message: BufferedMessage) -> bool:
        seen = self._seen.get(thread_key)
        if seen is None:
            seen = EventIdSet(self._dedup_capacity)
            self._seen[thread_key] = seen
        if not seen.add(message.event_id):
            return False

        bucket = self._messages.get(thread_key)
        if bucket is None:
            bucket = deque(maxlen=self._max_size)
            self._messages[thread_key] = bucket
        bucket.append(message)
        return True

    async def get_batch(self, thread_key: str, *, max_messages: int) -> list[BufferedMessage]:
        bucket = self._messages.get(thread_key)
        if not bucket:
            return []
        if max_messages <= 0:
            return list(bucket)
        # 最近的消息优先进入分析窗口
        return list(bucket)[-max_messages:]

    async def clear(self, thread_key: str) -> None:
        bucket = self._messages.get(thread_key)
        if bucket is not None:
            bucket.clear()

    async def size(self, thread_key: str) -> int:
        bucket = self._messages.get(thread_key)
        return len(bucket) if bucket else 0
