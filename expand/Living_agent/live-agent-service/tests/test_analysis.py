"""Test 2~7 —— 批量分析能力（需求文档第 25 节）。

全部走「未配置 API Key → 启发式分析器」路径，因此结果确定、可完全离线运行。
"""

from __future__ import annotations

import pytest

from app.analysis.schemas import AlertType, Severity

# --------------------------------------------------------------------------
# Test 2：问题识别
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_question_detection(copilot_service) -> None:
    messages = ["什么时候抽奖？", "几点抽奖啊？", "今天抽奖吗？"]
    insight = await copilot_service.analyze_messages(10001, "session_001", messages)

    assert insight.hot_questions, "应识别出观众问题"
    assert sum(item.count for item in insight.hot_questions) == 3


# --------------------------------------------------------------------------
# Test 3：问题聚合（口语化表述要能归并）
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_question_clustering(copilot_service) -> None:
    messages = ["什么时候抽奖？", "主播几点抽奖？", "抽奖啥时候开始？"]
    insight = await copilot_service.analyze_messages(10001, "session_001", messages)

    assert len(insight.hot_questions) == 1, "三条同义问题应聚合为一条"
    assert insight.hot_questions[0].count == 3


# --------------------------------------------------------------------------
# Test 4：热门话题抽取
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_topic_extraction(copilot_service) -> None:
    messages = ["新皮肤好看", "新皮肤多少钱", "新出的皮肤特效不错", "这个版本皮肤不错"]
    insight = await copilot_service.analyze_messages(10001, "session_001", messages)

    topics = [item.topic for item in insight.hot_topics]
    assert topics, "应提取出热门话题"
    assert any("皮肤" in topic for topic in topics)


# --------------------------------------------------------------------------
# Test 5：音频故障告警（需要一定的反馈数量）
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_audio_issue_alert(copilot_service) -> None:
    messages = [
        "声音太小",
        "听不清",
        "麦克风没声音",
        "声音好小",
        "声音太小了",
        "没声音",
        "主播麦克风声音很小",
        "声音有问题",
        "听不到声音",
        "音量太小了",
    ]
    insight = await copilot_service.analyze_messages(10001, "session_001", messages)

    audio_alerts = [item for item in insight.alerts if item.type is AlertType.AUDIO_ISSUE]
    assert audio_alerts, "应生成 AUDIO_ISSUE 告警"
    assert audio_alerts[0].count >= 10
    assert audio_alerts[0].level is Severity.HIGH


# --------------------------------------------------------------------------
# Test 6：隐私风险告警（Severity 优先，条数少也要 HIGH）
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_privacy_alert_with_single_message(copilot_service) -> None:
    messages = ["主播刚才手机号露出来了"]
    insight = await copilot_service.analyze_messages(10001, "session_001", messages)

    privacy_alerts = [item for item in insight.alerts if item.type is AlertType.PRIVACY_RISK]
    assert privacy_alerts, "隐私风险应触发告警"
    assert privacy_alerts[0].level is Severity.HIGH


@pytest.mark.asyncio
async def test_single_network_complaint_is_not_alarming(copilot_service) -> None:
    """原则 5：单条「好卡」不足以构成告警（批次中其余消息只是普通提问）。"""
    messages = ["好卡", "什么时候抽奖？", "几点抽奖？", "今天抽奖吗？"]
    insight = await copilot_service.analyze_messages(10001, "session_001", messages)

    network_alerts = [item for item in insight.alerts if item.type is AlertType.NETWORK_ISSUE]
    assert network_alerts == []


# --------------------------------------------------------------------------
# Test 7：低价值批次不能编造内容
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_low_value_batch_produces_empty_insight(copilot_service) -> None:
    messages = ["666", "哈哈哈", "牛", "来了"]
    insight = await copilot_service.analyze_messages(10001, "session_001", messages)

    assert insight.hot_questions == []
    assert insight.hot_topics == []
    assert insight.alerts == []
    assert insight.suggestion is None


# --------------------------------------------------------------------------
# FR-12：建议必须简短、可行动，且同时覆盖告警与高频问题
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_suggestion_combines_alert_and_question(copilot_service) -> None:
    messages = [
        "什么时候抽奖？",
        "几点抽奖？",
        "今天抽奖吗？",
        "声音太小",
        "听不清",
        "麦克风没声音",
    ]
    insight = await copilot_service.analyze_messages(10001, "session_001", messages)

    assert insight.suggestion is not None
    assert "麦克风" in insight.suggestion
    assert "抽奖" in insight.suggestion


# --------------------------------------------------------------------------
# 窗口信息应回填到洞察中
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_insight_carries_window_and_identity(copilot_service) -> None:
    insight = await copilot_service.analyze_messages(
        10001, "session_001", ["什么时候抽奖？"], window_start=1000, window_end=2000
    )
    assert insight.room_id == 10001
    assert insight.live_session_id == "session_001"
    assert insight.window_start == 1000
    assert insight.window_end == 2000
