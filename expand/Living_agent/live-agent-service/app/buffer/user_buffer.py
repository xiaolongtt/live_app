"""内存版 User Behavior Buffer（开发 / 测试用）。

与 Room Message Buffer 的关键差别：

- 隔离维度更细：``room + live_session + user``；
- 取数带**时间窗口**语义（默认最近 120 秒），而不是只按条数截断；
- 不同用户之间绝不共享队列。

未来升级 Redis 时，同样只需新增一个
:class:`~app.buffer.base.UserBehaviorBuffer` 子类。
"""

from __future__ import annotations

from collections import deque

from app.buffer.base import BufferedMessage, EventIdSet, UserBehaviorBuffer


class InMemoryUserBehaviorBuffer(UserBehaviorBuffer):
    """基于 ``dict`` + ``deque`` 的用户行为窗口实现。"""

    def __init__(self, *, max_size: int = 50, dedup_capacity: int = 2000) -> None:
        self._max_size = max(1, max_size)
        self._dedup_capacity = max(1, dedup_capacity)
        self._messages: dict[str, deque[BufferedMessage]] = {}
        self._seen: dict[str, EventIdSet] = {}

    async def append(self, user_key: str, message: BufferedMessage) -> bool:
        seen = self._seen.get(user_key)
        if seen is None:
            seen = EventIdSet(self._dedup_capacity)
            self._seen[user_key] = seen
        if not seen.add(message.event_id):
            return False

        bucket = self._messages.get(user_key)
        if bucket is None:
            bucket = deque(maxlen=self._max_size)
            self._messages[user_key] = bucket
        bucket.append(message)
        return True

    async def get_recent_messages(
        self,
        user_key: str,
        *,
        max_messages: int,
        window_seconds: int,
        now: int,
    ) -> list[BufferedMessage]:
        bucket = self._messages.get(user_key)
        if not bucket:
            return []

        earliest = now - max(0, window_seconds) * 1000
        recent = [item for item in bucket if item.timestamp >= earliest or item.timestamp <= 0]
        if max_messages > 0:
            recent = recent[-max_messages:]
        return recent

    async def clear(self, user_key: str) -> None:
        bucket = self._messages.get(user_key)
        if bucket is not None:
            bucket.clear()
