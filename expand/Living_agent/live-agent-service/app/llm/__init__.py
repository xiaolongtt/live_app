"""共享 LLM 能力：按配置装配 Chat 模型，条件不具备时自动降级。"""

from app.llm.provider import build_chat_model, is_llm_configured

__all__ = ["build_chat_model", "is_llm_configured"]
