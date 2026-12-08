"""Test 8 / Test 9 —— 房间与场次隔离，以及 Buffer 的基础行为。

隔离是 Host Copilot 的正确性底线：不同直播间的数据混在一起，
会直接产生错误的「高频问题」和「群体性告警」。
"""

from __future__ import annotations

import pytest

from app.buffer.base import BufferedMessage
from app.buffer.room_buffer import InMemoryMessageBuffer
from app.buffer.user_buffer import InMemoryUserBehaviorBuffer
from app.config.settings import Settings
from app.copilot.service import build_copilot_service
from app.events.dispatcher import EventDispatcher
from app.events.keys import build_user_key
from app.reply.graph import ReplyGraph
from app.reply.service import ReplyService


def _buffer() -> InMemoryMessageBuffer:
    return InMemoryMessageBuffer(max_size=50)


def _user_buffer() -> InMemoryUserBehaviorBuffer:
    return InMemoryUserBehaviorBuffer(max_size=50)


# --------------------------------------------------------------------------
# Test 8：不同房间完全隔离
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_buffers_are_isolated_by_room() -> None:
    buffer = _buffer()
    await buffer.append("room:10001:session:s1", BufferedMessage("e1", "什么时候抽奖？", 1))
    await buffer.append("room:10002:session:s1", BufferedMessage("e2", "声音太小", 2))

    assert await buffer.size("room:10001:session:s1") == 1
    assert await buffer.size("room:10002:session:s1") == 1

    room_a = await buffer.get_batch("room:10001:session:s1", max_messages=10)
    room_b = await buffer.get_batch("room:10002:session:s1", max_messages=10)
    assert [item.content for item in room_a] == ["什么时候抽奖？"]
    assert [item.content for item in room_b] == ["声音太小"]


@pytest.mark.asyncio
async def test_insights_are_isolated_by_room(copilot_service) -> None:
    await copilot_service.analyze_messages(
        10001, "session_001", ["什么时候抽奖？", "几点抽奖？", "今天抽奖吗？"]
    )
    await copilot_service.analyze_messages(
        10002, "session_001", ["声音太小", "听不清", "麦克风没声音", "声音好小"]
    )

    room_a = copilot_service.get_latest(10001, "session_001")
    room_b = copilot_service.get_latest(10002, "session_001")

    assert room_a is not None and room_b is not None
    assert room_a.room_id == 10001
    assert room_b.room_id == 10002
    # 房间 A 只讨论抽奖，房间 B 只在反馈声音问题，二者不能互相污染
    assert room_a.hot_questions and not room_a.alerts
    assert room_b.alerts and not room_b.hot_questions


# --------------------------------------------------------------------------
# Test 9：同一房间、不同场次也必须隔离
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_buffers_are_isolated_by_session() -> None:
    buffer = _buffer()
    await buffer.append("room:10001:session:session_a", BufferedMessage("e1", "A", 1))
    await buffer.append("room:10001:session:session_b", BufferedMessage("e2", "B", 2))

    assert await buffer.size("room:10001:session:session_a") == 1
    assert await buffer.size("room:10001:session:session_b") == 1
    await buffer.clear("room:10001:session:session_a")
    assert await buffer.size("room:10001:session:session_a") == 0
    assert await buffer.size("room:10001:session:session_b") == 1


@pytest.mark.asyncio
async def test_insights_are_isolated_by_session(copilot_service) -> None:
    await copilot_service.analyze_messages(
        10001, "session_a", ["什么时候抽奖？", "几点抽奖？", "今天抽奖吗？"]
    )
    assert copilot_service.get_latest(10001, "session_a") is not None
    assert copilot_service.get_latest(10001, "session_b") is None


# --------------------------------------------------------------------------
# 去重：MQ / HTTP 重试造成的重复投递必须被挡住
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_duplicate_event_id_is_rejected() -> None:
    buffer = _buffer()
    key = "room:10001:session:session_001"

    assert await buffer.append(key, BufferedMessage("evt_1", "666", 1)) is True
    assert await buffer.append(key, BufferedMessage("evt_1", "666", 1)) is False
    assert await buffer.size(key) == 1


@pytest.mark.asyncio
async def test_clear_keeps_dedup_memory() -> None:
    """清空窗口后，重试的同一条事件仍应被去重挡住。"""
    buffer = _buffer()
    key = "room:10001:session:session_001"
    await buffer.append(key, BufferedMessage("evt_1", "666", 1))
    await buffer.clear(key)
    assert await buffer.append(key, BufferedMessage("evt_1", "666", 1)) is False


# --------------------------------------------------------------------------
# 窗口触发：时间到 或 条数到，二者任一满足即分析
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_window_time_triggers_analysis(copilot_settings: Settings, make_live_event) -> None:
    clock = [1_700_000_000_000]
    service = build_copilot_service(copilot_settings, clock=lambda: clock[0])

    for index in range(3):
        event = make_live_event(content="什么时候抽奖？", event_id=f"evt_{index}")
        assert await service.ingest_event(event) is None, "窗口未到，不应触发分析"

    clock[0] += copilot_settings.copilot_window_seconds * 1000 + 1000
    event = make_live_event(content="几点抽奖？", event_id="evt_trigger")
    insight = await service.ingest_event(event)

    assert insight is not None, "时间窗口到期应触发分析"
    assert insight.hot_questions

    # 触发后窗口已重置：紧接着再发一条不应立刻再次分析
    follow_up = make_live_event(content="还有抽奖吗？", event_id="evt_after_trigger")
    assert await service.ingest_event(follow_up) is None


@pytest.mark.asyncio
async def test_message_count_triggers_analysis(make_live_event) -> None:
    settings = Settings(
        copilot_min_messages=3,
        copilot_max_messages=3,
        copilot_window_seconds=3600,  # 排除时间触发，只验证条数触发
    )
    service = build_copilot_service(settings)

    for index in range(2):
        event = make_live_event(content="什么时候抽奖？", event_id=f"evt_{index}")
        assert await service.ingest_event(event) is None

    insight = await service.ingest_event(make_live_event(content="几点抽奖？", event_id="evt_last"))
    assert insight is not None, "达到最大消息数应立即触发分析"


# --------------------------------------------------------------------------
# 与事件入口的集成：弹幕经 /events 进来后应进入 Copilot Buffer
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_event_pipeline_feeds_copilot(make_live_event) -> None:
    settings = Settings(
        copilot_min_messages=3,
        copilot_max_messages=3,
        copilot_window_seconds=3600,
    )
    service = build_copilot_service(settings)
    dispatcher = EventDispatcher(ReplyService(ReplyGraph()), service)

    for index in range(3):
        await dispatcher.dispatch(
            make_live_event(content="什么时候抽奖？", event_id=f"evt_{index}")
        )

    insight = service.get_latest(10001, "session_001")
    assert insight is not None
    assert insight.hot_questions


@pytest.mark.asyncio
async def test_dispatcher_works_without_copilot(event_dispatcher, make_live_event) -> None:
    """不接 Copilot 时，主链路（弹幕回复）依然完整可用。"""
    result = await event_dispatcher.dispatch(make_live_event(content="@AI 你好"))
    assert result.success is True
    assert result.processed is True


# --------------------------------------------------------------------------
# Test 15 / 16（用户行为窗口）：多房间、多场次同样必须隔离
# --------------------------------------------------------------------------

_USER_ARGS = {"max_messages": 20, "window_seconds": 120, "now": 1000}


@pytest.mark.asyncio
async def test_user_buffers_are_isolated_by_room_and_session() -> None:
    buffer = _user_buffer()

    await buffer.append(build_user_key(10001, "s1", 7), BufferedMessage("e1", "A", 900))
    await buffer.append(build_user_key(10002, "s1", 7), BufferedMessage("e2", "B", 900))
    await buffer.append(build_user_key(10001, "s2", 7), BufferedMessage("e3", "C", 900))

    same_room = await buffer.get_recent_messages(build_user_key(10001, "s1", 7), **_USER_ARGS)
    other_room = await buffer.get_recent_messages(build_user_key(10002, "s1", 7), **_USER_ARGS)
    other_session = await buffer.get_recent_messages(build_user_key(10001, "s2", 7), **_USER_ARGS)

    assert [item.content for item in same_room] == ["A"]
    assert [item.content for item in other_room] == ["B"]
    assert [item.content for item in other_session] == ["C"]


@pytest.mark.asyncio
async def test_user_buffer_window_filters_old_messages() -> None:
    """行为窗口按时间截断：窗口外的旧消息不参与行为统计。"""
    buffer = _user_buffer()
    key = build_user_key(10001, "s1", 7)
    await buffer.append(key, BufferedMessage("old", "很久以前", 1_000))
    await buffer.append(key, BufferedMessage("new", "刚刚", 200_000))

    recent = await buffer.get_recent_messages(
        key, max_messages=20, window_seconds=120, now=200_000
    )
    assert [item.content for item in recent] == ["刚刚"]


@pytest.mark.asyncio
async def test_user_buffer_deduplicates_event_id() -> None:
    buffer = _user_buffer()
    key = build_user_key(10001, "s1", 7)
    assert await buffer.append(key, BufferedMessage("evt_1", "刷屏", 1)) is True
    assert await buffer.append(key, BufferedMessage("evt_1", "刷屏", 1)) is False
