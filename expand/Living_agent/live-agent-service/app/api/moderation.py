"""用户行为风险与管理员审核接口。

    GET  /api/v1/moderation/reviews/{room_id}/{live_session_id}   某场直播的审核任务
    POST /api/v1/moderation/analyze-user                          单用户风险 Debug 分析
    POST /api/v1/moderation/reviews/{review_id}/decision          记录管理员决策

第二阶段**不真正执行禁言**：``decision`` 只更新审核状态，
真正的 ``mute_user()`` Tool 留到后续阶段接 Java IM / Moderation Service。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import get_moderation_service
from app.api.schemas import (
    AnalyzeUserRequest,
    ModerationReview,
    ReviewDecisionRequest,
    UserRiskResult,
)
from app.moderation.service import ModerationService

router = APIRouter(prefix="/api/v1/moderation", tags=["moderation"])


@router.get("/reviews/{room_id}/{live_session_id}", response_model=list[ModerationReview])
async def list_reviews(
    room_id: int,
    live_session_id: str,
    service: ModerationService = Depends(get_moderation_service),
) -> list[ModerationReview]:
    """列出该场直播的全部审核任务（按创建时间倒序）。

    没有任务时返回空列表——这与「尚未分析」不同，因此不用 404。
    """
    return await service.list_reviews(room_id, live_session_id)


@router.post("/analyze-user", response_model=UserRiskResult)
async def analyze_user(
    payload: AnalyzeUserRequest,
    service: ModerationService = Depends(get_moderation_service),
) -> UserRiskResult:
    """【development only】直接分析某个用户的一批发言。

    响应把整条链路摊开：行为特征 → 规则命中的阈值判断 → 风险类型 / 概率 / 证据 /
    建议动作 → 是否需要人工审核 → 生成（或刷新）的审核任务。
    """
    return await service.analyze_user(
        payload.room_id,
        payload.live_session_id,
        payload.user_id,
        payload.messages,
        threshold=payload.threshold,
    )


@router.post("/reviews/{review_id}/decision", response_model=ModerationReview)
async def decide_review(
    review_id: str,
    payload: ReviewDecisionRequest,
    service: ModerationService = Depends(get_moderation_service),
) -> ModerationReview:
    """记录管理员决策：APPROVED / REJECTED / WATCHING。

    只写审核状态，不下发任何处罚动作。
    """
    updated = await service.decide(review_id, payload.status, payload.note)
    if updated is None:
        raise HTTPException(status_code=404, detail="审核任务不存在")
    return updated
