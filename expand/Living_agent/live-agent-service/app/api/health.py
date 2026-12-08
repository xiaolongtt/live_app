"""存活检查接口。"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.schemas import HealthResponse

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """存活检查。"""
    # 只返回固定内容；只要进程能响应，就说明服务在运行。
    return HealthResponse(status="ok")
