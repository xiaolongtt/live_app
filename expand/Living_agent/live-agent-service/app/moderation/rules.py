"""行为特征计算与规则预筛（纯 Python，不调用 LLM）。

对应需求文档第 17 / 18 节：**不要所有用户都直接调用 LLM**。
先用普通代码算出行为特征，只有命中可疑规则的 ``risk_candidate`` 才进入 AI 分析。

    message_count / messages_per_minute / duplicate_count / repeat_ratio
    similar_message_ratio / same_message_max_repeat / mention_frequency
"""

from __future__ import annotations

from collections import Counter

from app.config.settings import Settings
from app.moderation.schemas import BehaviorFeatures

# 相似消息判定阈值：字符 bigram Jaccard 相似度。
# 取 0.7 是因为「主播真菜」与「主播真菜呀」这类口语化变体的相似度约 0.75，
# 而语义毫不相干的两句话（如「什么时候抽奖」与「什么时候开播」）只有约 0.43。
_SIMILARITY_THRESHOLD = 0.7

# 规则名（用于日志中的 rule_trigger）
RULE_MESSAGE_COUNT = "MESSAGE_COUNT"
RULE_REPEAT_COUNT = "REPEAT_COUNT"
RULE_REPEAT_RATIO = "REPEAT_RATIO"


def _bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[index : index + 2] for index in range(len(text) - 1)}


def _is_similar(left: str, right: str) -> bool:
    """基于字符 bigram 的 Jaccard 相似度判断两条消息是否高度相似。"""
    if left == right:
        return True
    left_grams = _bigrams(left)
    right_grams = _bigrams(right)
    if not left_grams or not right_grams:
        return False
    union = left_grams | right_grams
    if not union:
        return False
    return len(left_grams & right_grams) / len(union) >= _SIMILARITY_THRESHOLD


def calculate_behavior_features(
    messages: list[str],
    *,
    window_seconds: int,
) -> BehaviorFeatures:
    """从「同一个用户的一批发言」中提取行为特征。

    ``messages_per_minute`` 以观察窗口为分母计算（窗口内平均每分钟发言数），
    因此不依赖消息自带的时间戳，结果稳定可复现。
    """
    normalized = [message.strip() for message in messages if message and message.strip()]
    count = len(normalized)
    if count == 0:
        return BehaviorFeatures(
            message_count=0,
            messages_per_minute=0.0,
            duplicate_count=0,
            repeat_ratio=0.0,
            similar_message_ratio=0.0,
            same_message_max_repeat=0,
            mention_frequency=0.0,
        )

    counter = Counter(normalized)
    unique_count = len(counter)
    duplicate_count = count - unique_count
    same_message_max_repeat = max(counter.values())

    similar_hits = 0
    for index, message in enumerate(normalized):
        if any(
            other_index != index and _is_similar(message, other)
            for other_index, other in enumerate(normalized)
        ):
            similar_hits += 1

    mention_total = sum(message.count("@") for message in normalized)
    minutes = window_seconds / 60 if window_seconds > 0 else 1.0

    return BehaviorFeatures(
        message_count=count,
        messages_per_minute=round(count / minutes, 2),
        duplicate_count=duplicate_count,
        repeat_ratio=round(duplicate_count / count, 3),
        similar_message_ratio=round(similar_hits / count, 3),
        same_message_max_repeat=same_message_max_repeat,
        mention_frequency=round(mention_total / count, 3),
    )


def detect_rule_trigger(features: BehaviorFeatures, settings: Settings) -> str | None:
    """返回命中的可疑规则名；一条都没命中则返回 ``None``。

    规则（任一命中即视为风险候选，需求文档第 18 节）：

    - 窗口内消息数 >= ``SPAM_MESSAGE_COUNT_THRESHOLD``
    - 单条消息最大重复次数 >= ``REPEAT_COUNT_THRESHOLD``
    - 重复率 >= ``REPEAT_RATIO_THRESHOLD``
    """
    if features.message_count >= settings.spam_message_count_threshold:
        return RULE_MESSAGE_COUNT
    if features.same_message_max_repeat >= settings.repeat_count_threshold:
        return RULE_REPEAT_COUNT
    if features.repeat_ratio >= settings.repeat_ratio_threshold:
        return RULE_REPEAT_RATIO
    return None


def is_risk_candidate(features: BehaviorFeatures, settings: Settings) -> bool:
    """是否值得进入 AI 行为分析。"""
    return detect_rule_trigger(features, settings) is not None
