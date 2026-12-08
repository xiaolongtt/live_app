"""从环境变量 / .env 文件加载应用配置。

使用 pydantic-settings，配置只校验一次，并通过缓存的 :func:`get_settings`
访问器在整个进程中共享。
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """LiveAgent 服务的运行时配置。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # pydantic-settings 默认不区分大小写地匹配环境变量，
        # 因此 APP_NAME 映射到 app_name，OPENAI_API_KEY 映射到 openai_api_key。
        case_sensitive=False,
    )

    app_name: str = "live-agent-service"
    app_env: str = "development"
    log_level: str = "INFO"

    # --- LLM（Phase 2 起真正使用；未配置时 Host Copilot 自动降级为启发式分析）---
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 20.0

    # --- Phase 2：Host Copilot ---
    copilot_window_seconds: int = 30          # 分析窗口时长（秒）
    copilot_max_messages: int = 100           # 单批最大消息数（同时是 Buffer 上限）
    copilot_min_messages: int = 3             # 触发分析所需的最少有效消息数
    copilot_top_questions: int = 5            # 输出 Top N 高频问题
    copilot_top_topics: int = 5               # 输出 Top N 热门话题
    copilot_buffer_max_size: int = 500        # 单个房间+场次的 Buffer 容量上限
    copilot_debug_api_enabled: bool = True    # /api/v1/copilot/analyze（生产可关闭）

    # --- Phase 2：User Behavior Risk（个体行为风险）---
    user_behavior_window_seconds: int = 120   # 用户行为观察窗口（秒）
    user_behavior_max_messages: int = 20      # 行为窗口内最多保留的消息数
    spam_message_count_threshold: int = 8     # 触发规则预筛：窗口内消息数阈值
    repeat_count_threshold: int = 3           # 触发规则预筛：单条消息最大重复次数阈值
    repeat_ratio_threshold: float = 0.6       # 触发规则预筛：重复率阈值
    moderation_ai_threshold: float = 0.85     # 风险概率达到该值才创建管理员审核


@lru_cache
def get_settings() -> Settings:
    """返回进程级缓存的配置实例。"""
    return Settings()
