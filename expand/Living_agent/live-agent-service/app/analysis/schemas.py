"""弹幕分析的结果契约。

这一层是**与业务无关的分析能力**：输入一批弹幕文本，输出高频问题、热门话题、
直播间告警与建议。它不知道自己服务于 Host Copilot——未来任何「批量理解弹幕」
的场景都可以复用。

其中的 :class:`BatchAnalysis` **同时是 LLM Structured Output 的目标 Schema**
（需求文档第 19 / 26 节），禁止手工 ``json.loads`` 解析模型输出。
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class AlertType(str, Enum):
    """直播间告警类型（需求文档 FR-08）。"""

    AUDIO_ISSUE = "AUDIO_ISSUE"
    VIDEO_ISSUE = "VIDEO_ISSUE"
    NETWORK_ISSUE = "NETWORK_ISSUE"
    PRIVACY_RISK = "PRIVACY_RISK"
    MASS_COMPLAINT = "MASS_COMPLAINT"
    OTHER_IMPORTANT = "OTHER_IMPORTANT"


class Severity(str, Enum):
    """严重程度 / 优先级（告警等级与问题优先级共用这套词汇）。"""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class HotQuestion(BaseModel):
    """一个聚合后的高频问题（需求文档 FR-04 / FR-05）。"""

    question: str = Field(..., description="归并后的代表性问题")
    count: int = Field(..., description="该问题在本批次中出现的次数")
    priority: Severity = Field(..., description="优先级：HIGH / MEDIUM / LOW")
    examples: list[str] = Field(..., description="该问题的原始表述示例（1~3 条）")


class HotTopic(BaseModel):
    """一个热门话题（需求文档 FR-06 / FR-07）。"""

    topic: str = Field(..., description="话题关键词")
    score: float = Field(..., description="热度分数，0~1")
    message_count: int = Field(..., description="提到该话题的消息条数")


class RoomAlert(BaseModel):
    """一条直播间告警（需求文档 FR-08 / FR-09 / FR-10）。"""

    type: AlertType
    level: Severity
    count: int = Field(..., description="触发该告警的消息条数")
    message: str = Field(..., description="给主播看的一句话说明")


class BatchAnalysis(BaseModel):
    """一次 Room Batch 分析的原始结果。"""

    hot_questions: list[HotQuestion] = Field(default_factory=list)
    hot_topics: list[HotTopic] = Field(default_factory=list)
    alerts: list[RoomAlert] = Field(default_factory=list)
    suggestion: str | None = None


class MessageBatch(BaseModel):
    """一个分析窗口形成的消息批次（需求文档 FR-02）。"""

    room_id: int
    live_session_id: str
    window_start: int
    window_end: int
    messages: list[str] = Field(default_factory=list)
