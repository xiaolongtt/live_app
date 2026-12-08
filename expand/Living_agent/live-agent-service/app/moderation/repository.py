"""ModerationReview 的存储抽象与内存实现。

管理员审核任务需要被查询与更新状态，因此单独抽一层 Repository：
未来换成 PostgreSQL / Redis 时，图与服务层代码不用改。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.moderation.schemas import ModerationReview, ReviewStatus


class ModerationReviewRepository(ABC):
    """审核任务仓库。"""

    @abstractmethod
    async def upsert_pending(self, review: ModerationReview) -> ModerationReview:
        """写入审核任务。

        若该用户在该场直播中已有 ``PENDING`` 任务，则**原地刷新**它
        （更新概率、理由、证据、时间），而不是不断堆积重复任务。
        """

    @abstractmethod
    async def get(self, review_id: str) -> ModerationReview | None:
        """按 id 读取。"""

    @abstractmethod
    async def list_by_session(self, room_id: int, live_session_id: str) -> list[ModerationReview]:
        """列出某场直播的全部审核任务（按创建时间倒序）。"""

    @abstractmethod
    async def update_status(
        self,
        review_id: str,
        status: ReviewStatus,
        note: str | None = None,
    ) -> ModerationReview | None:
        """更新审核状态（管理员操作：批准 / 忽略 / 继续观察）。"""


class InMemoryModerationReviewRepository(ModerationReviewRepository):
    """内存实现（开发 / 测试用）。"""

    def __init__(self, *, capacity: int = 1000) -> None:
        self._capacity = max(1, capacity)
        self._reviews: dict[str, ModerationReview] = {}

    async def upsert_pending(self, review: ModerationReview) -> ModerationReview:
        existing = self._find_pending(review.room_id, review.live_session_id, review.user_id)
        if existing is not None:
            refreshed = existing.model_copy(
                update={
                    "risk_type": review.risk_type,
                    "probability": review.probability,
                    "severity": review.severity,
                    "reason": review.reason,
                    "evidence": review.evidence,
                    "recommended_action": review.recommended_action,
                    "created_at": review.created_at,
                }
            )
            self._reviews[refreshed.review_id] = refreshed
            return refreshed

        self._reviews[review.review_id] = review
        self._evict_if_needed()
        return review

    async def get(self, review_id: str) -> ModerationReview | None:
        return self._reviews.get(review_id)

    async def list_by_session(self, room_id: int, live_session_id: str) -> list[ModerationReview]:
        matched = [
            review
            for review in self._reviews.values()
            if review.room_id == room_id and review.live_session_id == live_session_id
        ]
        matched.sort(key=lambda item: (-item.created_at, item.review_id))
        return matched

    async def update_status(
        self,
        review_id: str,
        status: ReviewStatus,
        note: str | None = None,
    ) -> ModerationReview | None:
        review = self._reviews.get(review_id)
        if review is None:
            return None
        updated = review.model_copy(update={"status": status, "decision_note": note})
        self._reviews[review_id] = updated
        return updated

    def _find_pending(
        self, room_id: int, live_session_id: str, user_id: int
    ) -> ModerationReview | None:
        for review in self._reviews.values():
            if (
                review.room_id == room_id
                and review.live_session_id == live_session_id
                and review.user_id == user_id
                and review.status is ReviewStatus.PENDING
            ):
                return review
        return None

    def _evict_if_needed(self) -> None:
        if len(self._reviews) <= self._capacity:
            return
        oldest = min(self._reviews.values(), key=lambda item: item.created_at)
        self._reviews.pop(oldest.review_id, None)
