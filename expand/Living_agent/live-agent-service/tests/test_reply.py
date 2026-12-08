"""弹幕自动回复图（app/reply）的测试。"""

from __future__ import annotations

import pytest

from app.reply.graph import ReplyGraph
from app.reply.schemas import ReplyResult
from app.reply.service import ReplyService


async def run(event) -> ReplyResult:
    """用全新的图/服务运行一条弹幕，保证各用例彼此隔离。"""
    return await ReplyService(ReplyGraph()).handle(event)


# --------------------------------------------------------------------------
# @AI / @助手 触发回复
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_danmaku_mention_ai_is_processed(make_live_event) -> None:
    result = await run(make_live_event(content="@AI 你好"))
    assert result.processed is True
    assert result.response == "你好，我是 LiveAgent 直播助手。"


@pytest.mark.asyncio
async def test_danmaku_mention_assistant_is_processed(make_live_event) -> None:
    result = await run(make_live_event(content="@助手 在吗"))
    assert result.processed is True
    assert result.response is not None


# --------------------------------------------------------------------------
# 问句（含 ？）即使没有 @AI 也会被处理
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_danmaku_question_is_processed(make_live_event) -> None:
    result = await run(make_live_event(content="主播什么时候开播？"))
    assert result.processed is True
    assert result.response is not None


@pytest.mark.asyncio
async def test_danmaku_ascii_question_is_processed(make_live_event) -> None:
    result = await run(make_live_event(content="what time does the stream start?"))
    assert result.processed is True
    assert result.response is not None


# --------------------------------------------------------------------------
# 非问候问句返回占位回复
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_question_receives_placeholder_reply(make_live_event) -> None:
    result = await run(make_live_event(content="@AI 主播今天讲什么？"))
    assert result.processed is True
    assert result.response == "我已经收到你的直播问题，后续会通过直播上下文和 Tool 获取答案。"


# --------------------------------------------------------------------------
# 冷启动路径：不依赖任何外部服务
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_graph_runs_without_llm_key(make_live_event) -> None:
    result = await run(make_live_event(content="@AI 你好"))
    assert result.success is True
    assert result.processed is True
