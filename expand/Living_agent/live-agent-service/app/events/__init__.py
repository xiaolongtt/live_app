"""直播事件契约与分发。

- ``models``     ：LiveEvent / EventType（统一事件入口）
- ``filter``     ：弹幕自动回复的触发过滤
- ``keys``       ：房间 + 场次的会话键
- ``dispatcher`` ：把事件分发给各个消费方（回复 + Copilot）
"""

from app.events.models import EventType, LiveEvent

__all__ = ["EventType", "LiveEvent"]
