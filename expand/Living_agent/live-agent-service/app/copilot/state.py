"""Host Copilot 的 LangGraph State。

关键点：这里的 ``messages`` **只代表当前分析 Batch**，不是整场直播的所有消息，
更不是数据库。跨窗口的长期记忆属于后续阶段的 Room Memory（需求文档第 12 节）。
"""

from __future__ import annotations

from typing import Any, TypedDict


class HostCopilotState(TypedDict, total=False):
    """Host Copilot 分析流程的状态。

    ``total=False`` 让每个字段可选，节点只需返回自己负责的那部分（局部更新）。
    """

    # ---- 输入 ----
    room_id: int
    live_session_id: str
    messages: list[str]  # 本批原始弹幕（仅当前窗口）

    # ---- preprocess_messages 产出 ----
    cleaned_messages: list[str]  # Cheap Filter 之后的有效消息
    has_enough: bool  # 追加字段：有效消息是否达到触发阈值，供条件边使用

    # ---- analyze_batch 产出 ----
    hot_questions: list[dict[str, Any]]
    hot_topics: list[dict[str, Any]]
    alerts: list[dict[str, Any]]
    suggestion: str | None
    llm_used: bool  # 追加字段：本次分析是否真的调用了 LLM（可观测性）

    # ---- 窗口信息 ----
    batch_start: int
    batch_end: int

    # ---- build_host_insight 产出 ----
    insight: dict[str, Any]  # 追加字段：聚合完成的 HostInsight（dict 形式）

    # ---- 失败兜底 ----
    error: str | None
