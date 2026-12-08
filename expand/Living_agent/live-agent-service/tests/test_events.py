"""直播事件契约、触发过滤与 HTTP 入口（/api/v1/events、/health）的测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.events.filter import extract_danmaku_content, should_process_event
from app.events.keys import build_session_key
from app.events.models import EventType, LiveEvent
from app.main import app

# --------------------------------------------------------------------------
# LiveEvent 校验（非法事件 / 未支持的类型）
# --------------------------------------------------------------------------

def test_live_event_requires_event_type() -> None:
    with pytest.raises(ValidationError):
        LiveEvent(
            event_id="evt_1",
            room_id=10001,
            live_session_id="session_001",
            timestamp=1,
            payload={},
        )


def test_live_event_rejects_unsupported_event_type() -> None:
    with pytest.raises(ValidationError):
        LiveEvent(
            event_id="evt_1",
            event_type="UNKNOWN_TYPE",
            room_id=10001,
            live_session_id="session_001",
            timestamp=1,
            payload={},
        )


def test_live_event_parses_valid_danmaku(make_live_event) -> None:
    event = make_live_event(content="@AI 你好")
    assert event.event_type is EventType.DANMAKU
    assert extract_danmaku_content(event) == "@AI 你好"


# --------------------------------------------------------------------------
# 触发过滤：只有 @AI / @助手 / 问句才进入回复链路
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_danmaku_666_is_not_processed(reply_service, make_live_event) -> None:
    result = await reply_service.handle(make_live_event(content="666"))
    assert result.success is True
    assert result.processed is False
    assert result.response is None


@pytest.mark.asyncio
async def test_gift_event_is_not_processed(reply_service, make_live_event) -> None:
    event = make_live_event(event_type="GIFT", gift_name="rocket", count=1)
    result = await reply_service.handle(event)
    assert result.success is True
    assert result.processed is False


@pytest.mark.asyncio
async def test_danmaku_without_content_is_ignored(reply_service, make_live_event) -> None:
    event = make_live_event(content=None)
    assert should_process_event(event) is False
    result = await reply_service.handle(event)
    assert result.processed is False


# --------------------------------------------------------------------------
# 会话键：room + session
# --------------------------------------------------------------------------

def test_session_key_includes_room_and_session() -> None:
    assert build_session_key(10001, "session_001") == "room:10001:session:session_001"


@pytest.mark.asyncio
async def test_reply_returns_session_key(reply_service, make_live_event) -> None:
    result = await reply_service.handle(make_live_event(content="@AI 你好"))
    assert result.thread_id == "room:10001:session:session_001"


# --------------------------------------------------------------------------
# HTTP 入口
# --------------------------------------------------------------------------

def test_health_endpoint() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_events_endpoint_full_flow() -> None:
    body = {
        "event_id": "evt_http_001",
        "event_type": "DANMAKU",
        "room_id": 10001,
        "live_session_id": "session_001",
        "user_id": 20001,
        "timestamp": 1789000000000,
        "payload": {"content": "@AI 你好"},
    }
    with TestClient(app) as client:
        response = client.post("/api/v1/events", json=body)
    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "event_id": "evt_http_001",
        "processed": True,
        "response": "你好，我是 LiveAgent 直播助手。",
        "thread_id": "room:10001:session:session_001",
    }


def test_events_endpoint_rejects_invalid_event() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/events",
            json={"event_id": "evt_x", "event_type": "NOPE"},
        )
    assert response.status_code == 422
