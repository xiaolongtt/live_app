"""Host Copilot 的 HTTP 接口。

    GET  /api/v1/copilot/{room_id}/{live_session_id}   读取最新 HostInsight（正式接口）
    POST /api/v1/copilot/analyze                       直接分析一批弹幕（debug 专用）

拆成两个 router，是为了让 debug 接口可以按配置整体摘除
（``COPILOT_DEBUG_API_ENABLED=false``，见需求文档第 16 节）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import get_copilot_service
from app.api.schemas import AnalyzeRequest, HostInsight
from app.copilot.service import CopilotService

# 正式接口
router = APIRouter(prefix="/api/v1/copilot", tags=["copilot"])
# 开发调试接口（生产可关闭）
debug_router = APIRouter(prefix="/api/v1/copilot", tags=["copilot-debug"])


@router.get("/{room_id}/{live_session_id}", response_model=HostInsight)
async def get_host_insight(
    room_id: int,
    live_session_id: str,
    service: CopilotService = Depends(get_copilot_service),
) -> HostInsight:
    """获取该房间 + 场次当前最新的 HostInsight。

    - 路径参数由 FastAPI 负责类型转换与校验；
    - 尚未产生任何分析结果时返回 **404**（区别于「分析结果为空」——
      后者是 200 + 空列表，表示确实没有值得主播关注的信息）。
    """
    insight = service.get_latest(room_id, live_session_id)
    if insight is None:
        raise HTTPException(status_code=404, detail="该房间/场次暂无分析结果")
    return insight


@debug_router.post("/analyze", response_model=HostInsight)
async def analyze_batch(
    payload: AnalyzeRequest,
    service: CopilotService = Depends(get_copilot_service),
) -> HostInsight:
    """【development only】直接传入一批弹幕并返回 HostInsight。

    用于在不依赖 Java live_app / RocketMQ 的情况下独立验证 Copilot 效果，
    分析结果同样会登记为该房间+场次的最新洞察。
    """
    return await service.analyze_messages(
        payload.room_id,
        payload.live_session_id,
        payload.messages,
    )
