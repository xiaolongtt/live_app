"""Cheap Filter：进入 Batch Analysis 之前的低成本消息过滤。

全部逻辑为**纯 Python，不调用 LLM**（需求文档 FR-03）。目标是在消耗 Token 之前
把「666 / 哈哈 / 无意义复读」这类低价值弹幕挡掉，同时保留：

- 明确问句
- 有实际语义的陈述
- 故障反馈 / 投诉 / 建议
- 疑似重要提醒（声音、画面、隐私……）

判定顺序很关键：**故障与风险关键词优先**，因此像「听不清」「卡了」这种很短但
极重要的消息不会被长度规则误杀。
"""

from __future__ import annotations

import re
from typing import Iterable

# 纯数字灌水：666 / 888 / 233
_DIGIT_ONLY = re.compile(r"^\d+$")
# 纯标点 / 符号：！！！！！！ / ？？？？？
_PUNCT_ONLY = re.compile(r"^[\W_]+$")
# 笑声：hhh / 哈哈哈哈 / 嘿嘿 / 嘻嘻 / 呵呵
_LAUGH = re.compile(r"^[hH哈嘿嘻呵]{2,}$")

# 精确匹配的低价值短词（复读、灌水、无信息量吹捧）
_NOISE_WORDS: frozenset[str] = frozenset(
    {
        "666", "6666", "888", "233", "2333",
        "hhh", "hhhh", "哈哈", "哈哈哈", "哈哈哈哈", "哈哈哈哈哈",
        "嘿嘿", "嘻嘻", "呵呵", "笑死",
        "牛", "nb", "NB", "顶", "赞", "好评", "爱了",
        "来了", "打卡", "路过", "冒泡", "支持", "加油",
        "!!!!!!!!", "！！！！！！", "？？？？？",
    }
)

# 故障 / 风险关键词：命中即保留（即使消息极短）
_ALERT_KEYWORDS: tuple[str, ...] = (
    # 声音
    "声音", "麦克风", "麦克", "麦没", "听不清", "听不到", "没声", "断音",
    "杂音", "电流", "回音", "音量", "音画",
    # 画面
    "黑屏", "花屏", "画面", "没画面", "看不清", "屏幕", "卡屏",
    # 网络
    "卡", "卡顿", "延迟", "转圈", "掉线", "断流", "加载",
    # 隐私 / 风险
    "手机号", "身份证", "地址", "露", "泄露", "暴露", "隐私", "真名", "住址", "微信号",
    # 投诉
    "退钱", "骗子", "举报", "投诉", "差评", "退款",
)

# 疑问标记与疑问词
_QUESTION_MARKS: tuple[str, ...] = ("?", "？")
_QUESTION_WORDS: tuple[str, ...] = (
    "什么", "几点", "几时", "何时", "怎么", "为什么", "为啥", "吗", "多少",
    "哪个", "哪儿", "哪里", "如何", "能不能", "可不可以", "是不是", "有没有",
    "多久", "啥", "求", "请问", "告诉",
)

# 低于该长度的普通陈述视为无信息量（问句 / 故障反馈不受此限制）
MIN_CONTENT_LENGTH = 5


def is_low_value(text: str) -> bool:
    """判断一条弹幕是否属于低价值噪声（``True`` = 应丢弃）。"""
    normalized = text.strip()
    if not normalized:
        return True
    if _PUNCT_ONLY.match(normalized):
        return True
    if _DIGIT_ONLY.match(normalized):
        return True
    if _LAUGH.match(normalized):
        return True
    if normalized.lower() in _NOISE_WORDS:
        return True

    # ① 故障 / 风险反馈优先级最高：再短也要保留
    if any(keyword in normalized for keyword in _ALERT_KEYWORDS):
        return False

    # ② 明确问句
    if any(mark in normalized for mark in _QUESTION_MARKS):
        return False
    if any(word in normalized for word in _QUESTION_WORDS):
        return False

    # ③ 有一定长度的陈述句，认为有信息量
    return len(normalized) < MIN_CONTENT_LENGTH


def cheap_filter(messages: Iterable[str]) -> list[str]:
    """批量过滤消息，保持原顺序。

    注意：**不按内容去重**。同一句话被大量观众重复发送，本身就是
    「高频问题 / 群体性反馈」的信号，必须保留下来参与计数。
    """
    kept: list[str] = []
    for raw in messages:
        text = raw.strip()
        if is_low_value(text):
            continue
        kept.append(text)
    return kept
