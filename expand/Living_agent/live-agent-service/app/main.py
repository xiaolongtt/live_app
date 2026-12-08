"""FastAPI 应用入口。

只做装配：配置、日志、lifespan（各类单例只创建一次）、异常处理和路由注册。
业务逻辑在 ``app/copilot``（房间洞察）、``app/moderation``（用户风险）、
``app/analysis``、``app/reply`` 中。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api import copilot as copilot_api
from app.api import events as events_api
from app.api import health as health_api
from app.api import moderation as moderation_api
from app.config.settings import get_settings
from app.copilot.service import build_copilot_service
from app.events.dispatcher import EventDispatcher
from app.moderation.service import build_moderation_service
from app.reply.graph import ReplyGraph
from app.reply.service import ReplyExecutionError, ReplyService

logger = logging.getLogger(__name__)


def setup_logging(log_level: str) -> None:
    logging.basicConfig(
        level=log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """每个进程只创建一次：两条分析流水线、回复图、事件分发器。"""
    settings = get_settings()
    setup_logging(settings.log_level)

    # ── 主业务 A：Host Copilot（群体）── Room Buffer + 分析图 + 洞察缓存
    app.state.copilot_service = build_copilot_service(settings)
    logger.info("Host Copilot initialized")

    # ── 主业务 B：Moderation（个体）── User Buffer + 风险图 + 审核任务仓库
    app.state.moderation_service = build_moderation_service(settings)
    logger.info("Moderation (user behavior risk) initialized")

    # ── 辅助业务：弹幕自动回复（拥有共享的 InMemorySaver）──
    app.state.reply_service = ReplyService(ReplyGraph())
    logger.info("Reply graph initialized (InMemorySaver)")

    # ── 事件分发：回复主链路 + 两条分析旁路 ──
    app.state.dispatcher = EventDispatcher(
        app.state.reply_service,
        app.state.copilot_service,
        app.state.moderation_service,
    )

    yield

    # 暂无需要清理的持久化资源。


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, lifespan=lifespan)

    @app.exception_handler(ReplyExecutionError)
    async def handle_reply_execution_error(request: Request, exc: ReplyExecutionError):
        # 已在服务层记录完整上下文日志；响应保持通用即可。
        return JSONResponse(status_code=500, content={"detail": "reply execution failed"})

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception):
        logger.exception("unhandled internal error")
        return JSONResponse(status_code=500, content={"detail": "internal server error"})

    app.include_router(health_api.router)
    app.include_router(events_api.router)
    app.include_router(copilot_api.router)
    app.include_router(moderation_api.router)
    if settings.copilot_debug_api_enabled:
        app.include_router(copilot_api.debug_router)
    return app


app = create_app()
