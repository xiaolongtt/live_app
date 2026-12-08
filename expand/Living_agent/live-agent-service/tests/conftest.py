"""共享的 pytest 夹具与辅助函数。"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from app.config.settings import Settings
from app.copilot.service import CopilotService, build_copilot_service
from app.events.dispatcher import EventDispatcher
from app.events.models import EventType, LiveEvent
from app.moderation.service import ModerationService, build_moderation_service
from app.reply.graph import ReplyGraph
from app.reply.service import ReplyService


@pytest.fixture
def make_live_event() -> Callable[..., LiveEvent]:
    """返回一个「构造 LiveEvent」的工厂夹具。

    以夹具形式提供，测试函数只需把 ``make_live_event`` 声明为参数即可使用，
    无需从 conftest 导入（那是反模式）。默认构造房间 10001 / 场次 session_001 的一条弹幕。
    """

    def _make(
        event_type: str = "DANMAKU",
        content: str | None = None,
        room_id: int = 10001,
        live_session_id: str = "session_001",
        user_id: int | None = 20001,
        event_id: str = "evt_001",
        **payload_extra: Any,
    ) -> LiveEvent:
        payload: dict[str, Any] = dict(payload_extra)
        if content is not None:
            payload["content"] = content
        return LiveEvent(
            event_id=event_id,
            event_type=EventType(event_type),
            room_id=room_id,
            live_session_id=live_session_id,
            user_id=user_id,
            timestamp=1789000000000,
            payload=payload,
        )

    return _make


@pytest.fixture
def reply_service() -> ReplyService:
    """每个测试提供一个全新的回复服务（自带内存 checkpointer）。"""
    return ReplyService(ReplyGraph())


@pytest.fixture
def event_dispatcher(reply_service: ReplyService) -> EventDispatcher:
    """只含弹幕回复主链路的事件分发器（不接 Copilot）。"""
    return EventDispatcher(reply_service)


@pytest.fixture
def copilot_settings() -> Settings:
    """Host Copilot 测试配置：阈值调小，避免测试真的去等 30 秒 / 攒 100 条。"""
    return Settings(
        copilot_min_messages=3,
        copilot_max_messages=50,
        copilot_window_seconds=30,
        copilot_top_questions=5,
        copilot_top_topics=5,
        copilot_buffer_max_size=100,
    )


@pytest.fixture
def copilot_service(copilot_settings: Settings) -> CopilotService:
    """未配置 API Key 的 Copilot 服务 —— 走确定性启发式分析器，不产生网络调用。"""
    return build_copilot_service(copilot_settings)


@pytest.fixture
def moderation_settings() -> Settings:
    """用户行为风险测试配置（与需求文档第 38 节的默认值保持一致）。"""
    return Settings(
        user_behavior_window_seconds=120,
        user_behavior_max_messages=20,
        spam_message_count_threshold=8,
        repeat_count_threshold=3,
        repeat_ratio_threshold=0.6,
        moderation_ai_threshold=0.85,
    )


@pytest.fixture
def moderation_service(moderation_settings: Settings) -> ModerationService:
    """未配置 API Key 的风险服务 —— 走确定性启发式，不产生网络调用。"""
    return build_moderation_service(moderation_settings)
