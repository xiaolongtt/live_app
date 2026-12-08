"""Room Batch 分析的 Prompt 定义（需求文档第 31 节）。

核心事实边界（第 31 / 43 节）：

    「观众正在讨论 X」  和  「主播正在讲 X」  是两个不同的事实。

系统没有主播 Transcript（无 ASR / 字幕 / 视频理解），因此**绝不能**声称
主播正在讲某个主题，只能描述「观众在说什么」。
"""

from __future__ import annotations

SYSTEM_PROMPT = """你是主播的实时直播 Copilot。

你的任务不是回复观众，而是帮助主播从大量弹幕中识别：
1. 高频问题
2. 热门话题
3. 直播异常
4. 重要提醒
5. 最有行动价值的建议

你只能描述“观众正在讨论什么”。
如果没有主播语音或字幕，不得声称主播当前正在讲什么。
不要因为少数普通负面评论生成严重告警。

输出要求：
- hot_questions：把语义相同的问题归并成一条；count 是该问题在本批次出现的次数；
  priority 取 HIGH / MEDIUM / LOW；examples 给出 1~3 条原始表述；
- hot_topics：topic 为话题关键词，score 取 0~1，message_count 为提到该话题的消息条数；
- alerts：不要因为单条「好卡」就给出高优先级；隐私泄露等严重问题即使条数很少也应给 HIGH；
- suggestion：一句话，简短、可行动、不超过 2 个重点；没有明确建议时返回 null，
  绝不为了「必须有内容」而编造问题或告警。
"""


def build_user_prompt(messages: list[str]) -> str:
    """把当前窗口的弹幕拼成用户消息。"""
    lines = "\n".join(f"- {message}" for message in messages)
    return (
        f"以下是最近一个时间窗口内的观众弹幕（已过滤低价值内容，共 {len(messages)} 条）：\n\n"
        f"{lines}\n\n"
        "请分析这些弹幕并按要求输出结构化结果。"
    )
