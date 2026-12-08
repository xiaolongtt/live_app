"""Test 1 —— Cheap Filter（需求文档第 25 节）。

验证纯 Python 过滤器能把「666 / 哈哈哈哈 / 主播牛」这类低价值弹幕挡掉，
同时保留问句、故障反馈、隐私提醒与有语义的陈述。
"""

from __future__ import annotations

import pytest

from app.analysis.filter import cheap_filter, is_low_value

LOW_VALUE_MESSAGES = [
    "666",
    "哈哈哈哈",
    "主播牛",
    "牛",
    "来了",
    "233",
    "hhh",
    "！！！！！！",
    "？？？？？",
]

VALUABLE_MESSAGES = [
    "什么时候抽奖？",
    "几点抽奖啊？",
    "声音太小",
    "听不清",
    "麦克风没声音",
    "主播刚才手机号露出来了",
    "新皮肤好看",
]


# --------------------------------------------------------------------------
# Test 1：低价值消息被过滤
# --------------------------------------------------------------------------

@pytest.mark.parametrize("text", LOW_VALUE_MESSAGES)
def test_low_value_messages_are_dropped(text: str) -> None:
    assert is_low_value(text) is True


def test_low_value_batch_is_fully_filtered() -> None:
    assert cheap_filter(["666", "哈哈哈哈", "主播牛"]) == []


# --------------------------------------------------------------------------
# 高价值消息必须保留
# --------------------------------------------------------------------------

@pytest.mark.parametrize("text", VALUABLE_MESSAGES)
def test_valuable_messages_are_kept(text: str) -> None:
    assert is_low_value(text) is False


def test_filter_keeps_order_and_duplicates() -> None:
    """重复内容要保留 —— 同句刷屏本身就是「高频」信号。"""
    messages = ["666", "声音太小", "声音太小", "哈哈哈哈"]
    assert cheap_filter(messages) == ["声音太小", "声音太小"]


def test_short_alert_message_is_not_killed_by_length_rule() -> None:
    """「听不清」只有 3 个字，但属于故障反馈，必须保留。"""
    assert cheap_filter(["听不清"]) == ["听不清"]


def test_blank_and_whitespace_messages_are_dropped() -> None:
    assert cheap_filter(["", "   ", "\t"]) == []
