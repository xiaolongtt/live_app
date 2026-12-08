"""事件分发：把一条直播事件送给各个消费方。

这里是「事件进来之后要做什么」的唯一编排点。三条支路地位不同：

- **主链路**：:class:`app.reply.service.ReplyService` 跑弹幕自动回复图，
  它的返回值就是 ``POST /api/v1/events`` 的响应；
- **旁路 A（群体）**：:class:`app.copilot.service.CopilotService` 把弹幕写入 Room Buffer，
  等待窗口触发批量洞察；
- **旁路 B（个体）**：:class:`app.moderation.service.ModerationService` 把弹幕写入该用户的
  行为窗口，命中规则时做风险分析。

两条旁路的任何异常都在这里被吞掉并记录日志——它们绝不允许影响主链路。
"""

from __future__ import annotations

import logging

from app.copilot.service import CopilotService
from app.events.models import LiveEvent
from app.moderation.service import ModerationService
from app.reply.schemas import ReplyResult
from app.reply.service import ReplyService

logger = logging.getLogger(__name__)


class EventDispatcher:
    """把一个已校验的 LiveEvent 分发给回复链路与两条分析旁路。"""

    def __init__(
        self,
        reply: ReplyService,
        copilot: CopilotService | None = None,
        moderation: ModerationService | None = None,
    ) -> None:
        self._reply = reply
        # 旁路均可选；为 None 时退化为「只做弹幕回复」
        self._copilot = copilot
        self._moderation = moderation

    async def dispatch(self, event: LiveEvent) -> ReplyResult:
        """跑完主链路后投喂各条旁路，返回主链路结果。"""
        result = await self._reply.handle(event)
        await self._feed_copilot(event)
        await self._feed_moderation(event)
        return result

    async def _feed_copilot(self, event: LiveEvent) -> None:
        """旁路 A：房间级群体分析（失败不影响主链路）。"""
        if self._copilot is None:
            return
        try:
            await self._copilot.ingest_event(event)
        except Exception:
            logger.exception(
                "Host Copilot 投喂失败（不影响主流程）：event_id=%s room_id=%s live_session_id=%s",
                event.event_id,
                event.room_id,
                event.live_session_id,
            )

    async def _feed_moderation(self, event: LiveEvent) -> None:
        """旁路 B：用户级风险检测（失败不影响主链路，也不产生任何处罚）。"""
        if self._moderation is None:
            return
        try:
            await self._moderation.ingest_event(event)
        except Exception:
            logger.exception(
                "Moderation 投喂失败（不影响主流程）：event_id=%s user_id=%s",
                event.event_id,
                event.user_id,
            )
