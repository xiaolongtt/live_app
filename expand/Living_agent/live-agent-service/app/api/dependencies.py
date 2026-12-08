"""FastAPI 依赖注入提供者。

集中在一处声明，路由函数只依赖这些「提供者函数」，不关心对象从哪来。
所有实例都在 ``lifespan`` 中创建一次并挂在 ``app.state`` 上，
因此同一应用实例内共享同一份图状态与缓存。
"""

from __future__ import annotations

from fastapi import Request

from app.copilot.service import CopilotService
from app.events.dispatcher import EventDispatcher
from app.moderation.service import ModerationService


def get_dispatcher(request: Request) -> EventDispatcher:
    """事件分发器（回复主链路 + Copilot 旁路 + Moderation 旁路）。"""
    return request.app.state.dispatcher


def get_copilot_service(request: Request) -> CopilotService:
    """Host Copilot 服务（Buffer + 分析图 + 最新洞察缓存）。"""
    return request.app.state.copilot_service


def get_moderation_service(request: Request) -> ModerationService:
    """用户行为风险服务（用户行为 Buffer + 风险图 + 审核任务仓库）。"""
    return request.app.state.moderation_service
