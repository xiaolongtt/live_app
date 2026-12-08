"""共享的 LLM 提供者。

房间分析与用户风险分析都需要一个「按配置装配好的 Chat 模型」，
把这段逻辑集中在这里，避免每个分析器都重复一遍懒加载与可用性判断。

设计约束（需求文档第 35 节）：**LLM 永远不是硬依赖**。
未配置 ``OPENAI_API_KEY``、或未安装 ``langchain-openai`` 时，
:func:`build_chat_model` 返回 ``None``，调用方自动降级到纯 Python 实现。
"""

from __future__ import annotations

import logging
from importlib.util import find_spec
from typing import Any

from app.config.settings import Settings

logger = logging.getLogger(__name__)

_LANGCHAIN_OPENAI = "langchain_openai"


def is_llm_configured(settings: Settings) -> bool:
    """是否具备调用真实 LLM 的条件（有 Key 且依赖已安装）。"""
    if not settings.openai_api_key:
        return False
    if find_spec(_LANGCHAIN_OPENAI) is None:
        logger.warning("已配置 OPENAI_API_KEY 但未安装 langchain-openai，将降级为本地实现")
        return False
    return True


def build_chat_model(settings: Settings) -> Any | None:
    """按配置构造 Chat 模型；条件不具备时返回 ``None``。

    返回的是 LangChain ``BaseChatModel``，调用方用
    ``model.with_structured_output(SomeSchema)`` 拿到结构化输出链。
    """
    if not is_llm_configured(settings):
        if not settings.openai_api_key:
            logger.info("未配置 OPENAI_API_KEY，使用本地实现（不调用 LLM）")
        return None

    # 懒加载：只有真正需要时才导入 langchain-openai
    from langchain_openai import ChatOpenAI

    logger.info("已启用 LLM：model=%s", settings.openai_model)
    return ChatOpenAI(
        model=settings.openai_model,
        api_key=settings.openai_api_key,
        timeout=settings.llm_timeout_seconds,
        temperature=0.0,
        max_retries=1,
    )
