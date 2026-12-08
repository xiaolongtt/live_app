"""Host Copilot：从海量弹幕中提取主播真正需要关注的洞察（主业务）。"""

from app.copilot.schemas import HostInsight
from app.copilot.service import CopilotService, build_copilot_service

__all__ = ["CopilotService", "HostInsight", "build_copilot_service"]
