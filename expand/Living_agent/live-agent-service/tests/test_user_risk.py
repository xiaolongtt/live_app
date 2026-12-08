"""用户行为风险检测测试（需求文档第 40 节 Test 7~14、17）。

全部走「未配置 API Key → 启发式分析器」路径，结果确定、可完全离线运行。
"""

from __future__ import annotations

import pytest

from app.analysis.schemas import Severity
from app.buffer.base import BufferedMessage
from app.buffer.user_buffer import InMemoryUserBehaviorBuffer
from app.config.settings import Settings
from app.events.keys import build_user_key
from app.moderation.analyzer import FallbackUserRiskAnalyzer, HeuristicUserRiskAnalyzer
from app.moderation.graph import UserRiskGraph
from app.moderation.nodes import UserRiskNodes
from app.moderation.repository import InMemoryModerationReviewRepository
from app.moderation.rules import (
    RULE_MESSAGE_COUNT,
    RULE_REPEAT_COUNT,
    calculate_behavior_features,
    detect_rule_trigger,
    is_risk_candidate,
)
from app.moderation.schemas import RecommendedAction, ReviewStatus, RiskType
from app.moderation.service import ModerationService, build_moderation_service

# --- 需求文档验收 Demo 的输入 -------------------------------------------

# Demo C：同一句话刷屏
REPETITIVE_MESSAGES = ["抽奖了吗"] * 4

# Demo D：持续攻击（3 条重复辱骂 + 1 条单独辱骂 + 1 条仅表达不满）
HARASSMENT_MESSAGES = ["主播真菜", "主播真菜", "不会玩别玩", "垃圾主播", "主播真菜"]

NORMAL_MESSAGES = ["主播好厉害", "这操作太秀了", "学到了"]

SPAM_MESSAGES = [
    "今天更新了什么",
    "这版本好玩吗",
    "主播什么段位",
    "我也想学这个",
    "装备怎么配",
    "地图有点小",
    "音乐不错",
    "画质很清晰",
]

ROOM_ID = 10001
SESSION = "session_001"
USER_ID = 20001


# ==========================================================================
# 行为特征与规则预筛（第 17 / 18 节）
# ==========================================================================

def test_features_count_repetition() -> None:
    features = calculate_behavior_features(REPETITIVE_MESSAGES, window_seconds=120)

    assert features.message_count == 4
    assert features.same_message_max_repeat == 4
    assert features.duplicate_count == 3
    assert features.repeat_ratio == 0.75


def test_features_detect_similar_messages() -> None:
    features = calculate_behavior_features(["主播真菜", "主播真菜呀"], window_seconds=120)
    assert features.similar_message_ratio > 0


def test_rule_prefilter_repeat_count(moderation_settings: Settings) -> None:
    features = calculate_behavior_features(REPETITIVE_MESSAGES, window_seconds=120)
    assert detect_rule_trigger(features, moderation_settings) == RULE_REPEAT_COUNT


def test_rule_prefilter_message_count(moderation_settings: Settings) -> None:
    features = calculate_behavior_features(SPAM_MESSAGES, window_seconds=120)
    assert detect_rule_trigger(features, moderation_settings) == RULE_MESSAGE_COUNT


def test_rule_prefilter_skips_normal_and_single_insult(moderation_settings: Settings) -> None:
    """规则能做的不要调 LLM：正常用户与单条负面消息都不该进入 AI 分析。"""
    normal = calculate_behavior_features(NORMAL_MESSAGES, window_seconds=120)
    single = calculate_behavior_features(["主播真菜"], window_seconds=120)

    assert is_risk_candidate(normal, moderation_settings) is False
    assert is_risk_candidate(single, moderation_settings) is False


# ==========================================================================
# Test 7：正常用户
# ==========================================================================

@pytest.mark.asyncio
async def test_normal_user_is_not_flagged(moderation_service: ModerationService) -> None:
    result = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, NORMAL_MESSAGES)

    assert result.risk_type is RiskType.NORMAL
    assert result.probability == 0.0
    assert result.severity is Severity.LOW
    assert result.requires_review is False
    assert result.recommended_action is RecommendedAction.IGNORE
    assert result.review is None


# ==========================================================================
# Test 8：REPETITIVE（Demo C）
# ==========================================================================

@pytest.mark.asyncio
async def test_repetitive_user_is_flagged(moderation_service: ModerationService) -> None:
    result = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, REPETITIVE_MESSAGES)

    assert result.risk_type is RiskType.REPETITIVE
    assert result.probability > 0
    assert result.evidence
    assert "重复" in result.reason


# ==========================================================================
# Test 9：SPAM
# ==========================================================================

@pytest.mark.asyncio
async def test_spam_user_is_flagged(moderation_service: ModerationService) -> None:
    result = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, SPAM_MESSAGES)

    assert result.risk_type is RiskType.SPAM
    assert result.features.message_count == len(SPAM_MESSAGES)


# ==========================================================================
# Test 10：HARASSMENT（Demo D）
# ==========================================================================

@pytest.mark.asyncio
async def test_harassment_user_is_flagged(moderation_service: ModerationService) -> None:
    result = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, HARASSMENT_MESSAGES)

    assert result.risk_type is RiskType.HARASSMENT
    assert result.severity is Severity.HIGH
    assert result.probability >= 0.85
    assert len(result.evidence) >= 2


# ==========================================================================
# Test 11：单条负面消息不能直接高风险
# ==========================================================================

@pytest.mark.asyncio
async def test_single_negative_message_is_not_high_risk(
    moderation_service: ModerationService,
) -> None:
    """第 20 / 43 节：不能因为一句「主播真菜」就判定为高风险用户。"""
    result = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, ["主播真菜"])

    assert result.requires_review is False
    assert result.review is None
    assert result.probability < 0.85
    assert result.severity is not Severity.HIGH


# ==========================================================================
# Test 12 / 13：阈值判定
# ==========================================================================

@pytest.mark.asyncio
async def test_review_created_above_threshold(moderation_service: ModerationService) -> None:
    result = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, HARASSMENT_MESSAGES)

    assert result.requires_review is True
    assert result.review is not None
    assert result.review.status is ReviewStatus.PENDING
    assert result.review.recommended_action is RecommendedAction.REVIEW_FOR_MUTE

    reviews = await moderation_service.list_reviews(ROOM_ID, SESSION)
    assert [item.review_id for item in reviews] == [result.review.review_id]


@pytest.mark.asyncio
async def test_no_review_below_threshold(moderation_service: ModerationService) -> None:
    """SPAM 概率低于 0.85：只记录，不创建审核任务。"""
    result = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, SPAM_MESSAGES)

    assert result.probability < 0.85
    assert result.requires_review is False
    assert result.review is None
    assert await moderation_service.list_reviews(ROOM_ID, SESSION) == []


@pytest.mark.asyncio
async def test_threshold_is_configurable(moderation_service: ModerationService) -> None:
    """主播可以调低阈值，让「继续观察」级的行为也进入审核。"""
    default_result = await moderation_service.analyze_user(
        ROOM_ID, SESSION, USER_ID, REPETITIVE_MESSAGES
    )
    strict_result = await moderation_service.analyze_user(
        ROOM_ID, SESSION, USER_ID, REPETITIVE_MESSAGES, threshold=0.70
    )

    assert strict_result.threshold == 0.70
    assert strict_result.requires_review is True
    assert default_result.requires_review != strict_result.requires_review


@pytest.mark.asyncio
async def test_duplicate_reviews_are_refreshed_not_stacked(
    moderation_service: ModerationService,
) -> None:
    """同一用户重复触发时刷新既有 PENDING 任务，而不是不断堆积。"""
    first = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, HARASSMENT_MESSAGES)
    second = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, HARASSMENT_MESSAGES)

    assert first.review is not None and second.review is not None
    assert first.review.review_id == second.review.review_id
    assert len(await moderation_service.list_reviews(ROOM_ID, SESSION)) == 1


# ==========================================================================
# Test 14：多用户隔离
# ==========================================================================

@pytest.mark.asyncio
async def test_user_buffers_are_isolated() -> None:
    buffer = InMemoryUserBehaviorBuffer()
    args = {"max_messages": 20, "window_seconds": 120, "now": 1000}

    await buffer.append(
        build_user_key(ROOM_ID, SESSION, 1001), BufferedMessage("e1", "刷屏消息", 900)
    )
    await buffer.append(
        build_user_key(ROOM_ID, SESSION, 1002), BufferedMessage("e2", "正常消息", 900)
    )

    user_a = await buffer.get_recent_messages(build_user_key(ROOM_ID, SESSION, 1001), **args)
    user_b = await buffer.get_recent_messages(build_user_key(ROOM_ID, SESSION, 1002), **args)

    assert [item.content for item in user_a] == ["刷屏消息"]
    assert [item.content for item in user_b] == ["正常消息"]


@pytest.mark.asyncio
async def test_one_user_spam_does_not_affect_another(moderation_service: ModerationService) -> None:
    """绝不能把多个用户的消息合并成一个人的行为（第 36 节）。"""
    spamming = await moderation_service.analyze_user(ROOM_ID, SESSION, 1001, REPETITIVE_MESSAGES)
    innocent = await moderation_service.analyze_user(ROOM_ID, SESSION, 1002, NORMAL_MESSAGES)

    assert spamming.risk_type is RiskType.REPETITIVE
    assert innocent.risk_type is RiskType.NORMAL
    assert innocent.features.message_count == len(NORMAL_MESSAGES)


# ==========================================================================
# 管理员决策：只记录，不处罚
# ==========================================================================

@pytest.mark.asyncio
async def test_decision_updates_status_without_punishment(
    moderation_service: ModerationService,
) -> None:
    result = await moderation_service.analyze_user(ROOM_ID, SESSION, USER_ID, HARASSMENT_MESSAGES)
    assert result.review is not None

    decided = await moderation_service.decide(
        result.review.review_id, ReviewStatus.WATCHING, note="先观察"
    )
    assert decided is not None
    assert decided.status is ReviewStatus.WATCHING
    assert decided.decision_note == "先观察"

    missing = await moderation_service.decide("rev_not_exists", ReviewStatus.APPROVED)
    assert missing is None


# ==========================================================================
# 事件入口集成：弹幕进来后应进入该用户的行为窗口
# ==========================================================================

@pytest.mark.asyncio
async def test_event_pipeline_feeds_user_buffer(
    moderation_settings: Settings, make_live_event
) -> None:
    service = build_moderation_service(moderation_settings)

    for index, content in enumerate(HARASSMENT_MESSAGES):
        await service.ingest_event(
            make_live_event(content=content, event_id=f"evt_{index}", user_id=USER_ID)
        )

    reviews = await service.list_reviews(ROOM_ID, "session_001")
    assert reviews, "持续攻击应在达到阈值后生成审核任务"


# ==========================================================================
# Test 17：LLM 失败兜底
# ==========================================================================

class _FailingRiskAnalyzer:
    """模拟 LLM timeout：每次调用都抛异常。"""

    used_llm = False
    name = "always-timeout"

    async def analyze(self, user_id: int, messages: list[str], features):
        raise TimeoutError("mock LLM timeout")


def _service_with(analyzer, settings: Settings) -> ModerationService:
    """用指定分析器装配服务（图与仓库共享同一个 repository 实例）。"""
    repository = InMemoryModerationReviewRepository()
    nodes = UserRiskNodes(analyzer, repository, settings=settings)
    return ModerationService(
        graph=UserRiskGraph(nodes),
        repository=repository,
        buffer=InMemoryUserBehaviorBuffer(),
        settings=settings,
    )


@pytest.mark.asyncio
async def test_llm_timeout_does_not_create_punishment(moderation_settings: Settings) -> None:
    """第 35 节：宁愿不判，也不要错误地高风险处罚。"""
    service = _service_with(_FailingRiskAnalyzer(), moderation_settings)

    result = await service.analyze_user(ROOM_ID, SESSION, USER_ID, HARASSMENT_MESSAGES)

    assert result.requires_review is False
    assert result.review is None
    assert result.error is not None
    assert await service.list_reviews(ROOM_ID, SESSION) == []


@pytest.mark.asyncio
async def test_fallback_analyzer_survives_llm_failure(moderation_settings: Settings) -> None:
    analyzer = FallbackUserRiskAnalyzer(
        primary=_FailingRiskAnalyzer(),
        fallback=HeuristicUserRiskAnalyzer(moderation_settings),
    )

    result = await analyzer.analyze(
        USER_ID,
        HARASSMENT_MESSAGES,
        calculate_behavior_features(HARASSMENT_MESSAGES, window_seconds=120),
    )

    assert analyzer.used_llm is False
    assert result.risk_type is RiskType.HARASSMENT
