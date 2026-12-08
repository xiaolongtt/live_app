"""Host Copilot 的 HTTP 接口测试 + Test 10（LLM 失败兜底）。

需求文档第 25 节 Test 10 要求：

    模拟 LLM timeout → API 不 crash，Buffer 服务仍然正常，返回可控结果。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.analysis.analyzer import FallbackAnalyzer, HeuristicAnalyzer
from app.analysis.schemas import AlertType
from app.buffer.room_buffer import InMemoryMessageBuffer
from app.config.settings import Settings
from app.copilot.graph import HostCopilotGraph
from app.copilot.nodes import CopilotNodes
from app.copilot.service import CopilotService
from app.main import app

QUESTION_BATCH = [
    "什么时候抽奖？",
    "几点抽奖啊？",
    "今天抽奖吗？",
    "抽奖啥时候开始？",
    "主播几点抽奖？",
]


@pytest.fixture
def client() -> TestClient:
    """带 lifespan 的测试客户端：每个用例都会拿到全新的 Copilot 服务。"""
    with TestClient(app) as test_client:
        yield test_client


# --------------------------------------------------------------------------
# 路由注册
# --------------------------------------------------------------------------

def test_copilot_routes_are_registered() -> None:
    # 用 OpenAPI schema 断言，避免依赖 Starlette 内部的路由对象结构
    paths = set(app.openapi()["paths"])
    assert "/api/v1/copilot/{room_id}/{live_session_id}" in paths
    assert "/api/v1/copilot/analyze" in paths


# --------------------------------------------------------------------------
# GET /api/v1/copilot/{room_id}/{live_session_id}
# --------------------------------------------------------------------------

def test_get_insight_returns_404_before_any_analysis(client: TestClient) -> None:
    response = client.get("/api/v1/copilot/99999/session_none")
    assert response.status_code == 404
    assert "暂无分析结果" in response.json()["detail"]


def test_get_insight_after_analysis(client: TestClient) -> None:
    analyze = client.post(
        "/api/v1/copilot/analyze",
        json={"room_id": 10003, "live_session_id": "session_001", "messages": QUESTION_BATCH},
    )
    assert analyze.status_code == 200

    response = client.get("/api/v1/copilot/10003/session_001")
    assert response.status_code == 200
    payload = response.json()
    assert payload["room_id"] == 10003
    assert payload["live_session_id"] == "session_001"
    assert payload["hot_questions"]
    assert payload["hot_questions"][0]["count"] == 5


# --------------------------------------------------------------------------
# POST /api/v1/copilot/analyze（debug 接口）
# --------------------------------------------------------------------------

def test_debug_analyze_returns_host_insight(client: TestClient) -> None:
    response = client.post(
        "/api/v1/copilot/analyze",
        json={"room_id": 10001, "live_session_id": "session_001", "messages": QUESTION_BATCH},
    )
    assert response.status_code == 200
    payload = response.json()

    assert set(payload) >= {
        "room_id",
        "live_session_id",
        "window_start",
        "window_end",
        "hot_questions",
        "hot_topics",
        "alerts",
        "suggestion",
    }
    assert payload["hot_questions"]


def test_debug_analyze_detects_audio_alert(client: TestClient) -> None:
    messages = [
        "声音太小", "听不清", "麦克风没声音", "声音好小", "声音太小了",
        "没声音", "主播麦克风声音很小", "声音有问题", "听不到声音", "音量太小了",
    ]
    response = client.post(
        "/api/v1/copilot/analyze",
        json={"room_id": 10001, "live_session_id": "session_001", "messages": messages},
    )
    assert response.status_code == 200
    alerts = response.json()["alerts"]
    assert any(item["type"] == AlertType.AUDIO_ISSUE.value for item in alerts)


def test_debug_analyze_low_value_batch_is_empty(client: TestClient) -> None:
    response = client.post(
        "/api/v1/copilot/analyze",
        json={
            "room_id": 10001,
            "live_session_id": "session_001",
            "messages": ["666", "哈哈哈", "牛", "来了"],
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["hot_questions"] == []
    assert payload["alerts"] == []
    assert payload["suggestion"] is None


def test_debug_analyze_rejects_empty_messages(client: TestClient) -> None:
    response = client.post(
        "/api/v1/copilot/analyze",
        json={"room_id": 10001, "live_session_id": "session_001", "messages": []},
    )
    assert response.status_code == 422


def test_insight_is_isolated_per_room_via_api(client: TestClient) -> None:
    client.post(
        "/api/v1/copilot/analyze",
        json={"room_id": 10001, "live_session_id": "s1", "messages": QUESTION_BATCH},
    )
    client.post(
        "/api/v1/copilot/analyze",
        json={
            "room_id": 10002,
            "live_session_id": "s1",
            "messages": ["声音太小", "听不清", "麦克风没声音", "声音好小", "没声音"],
        },
    )

    room_a = client.get("/api/v1/copilot/10001/s1").json()
    room_b = client.get("/api/v1/copilot/10002/s1").json()

    assert room_a["hot_questions"] and not room_a["alerts"]
    assert room_b["alerts"] and not room_b["hot_questions"]


def test_events_endpoint_still_works(client: TestClient) -> None:
    """事件入口不能被 Copilot 改造破坏。"""
    response = client.post(
        "/api/v1/events",
        json={
            "event_id": "evt_phase2",
            "event_type": "DANMAKU",
            "room_id": 10001,
            "live_session_id": "session_001",
            "user_id": 20001,
            "timestamp": 1789000000000,
            "payload": {"content": "@AI 你好"},
        },
    )
    assert response.status_code == 200
    assert response.json()["processed"] is True


# --------------------------------------------------------------------------
# Test 10：LLM 失败必须被兜住
# --------------------------------------------------------------------------


class _TimeoutAnalyzer:
    """模拟 LLM timeout 的分析器：每次调用都抛异常。"""

    used_llm = False
    name = "always-timeout"

    async def analyze(self, messages: list[str]):
        raise TimeoutError("mock LLM timeout")


@pytest.mark.asyncio
async def test_fallback_analyzer_survives_llm_timeout() -> None:
    analyzer = FallbackAnalyzer(primary=_TimeoutAnalyzer(), fallback=HeuristicAnalyzer())

    result = await analyzer.analyze(["什么时候抽奖？", "几点抽奖？", "今天抽奖吗？"])

    assert analyzer.used_llm is False
    assert result.hot_questions, "降级到启发式后仍然应有可用结果"


@pytest.mark.asyncio
async def test_service_returns_empty_insight_when_analyzer_always_fails(
    copilot_settings: Settings,
) -> None:
    """分析器彻底失败时：不抛异常、返回空洞察、服务继续可用。"""
    nodes = CopilotNodes(
        _TimeoutAnalyzer(),
        min_messages=copilot_settings.copilot_min_messages,
        max_messages=copilot_settings.copilot_max_messages,
        top_questions=copilot_settings.copilot_top_questions,
        top_topics=copilot_settings.copilot_top_topics,
    )
    service = CopilotService(
        graph=HostCopilotGraph(nodes),
        buffer=InMemoryMessageBuffer(),
        settings=copilot_settings,
    )

    insight = await service.analyze_messages(
        10001, "session_001", ["声音太小", "听不清", "麦克风没声音"]
    )
    assert insight.hot_questions == []
    assert insight.hot_topics == []
    assert insight.alerts == []
    assert insight.suggestion is None

    # 旁路失败不影响后续：服务仍能继续分析（同样安全返回）
    again = await service.analyze_messages(10001, "session_001", ["什么时候抽奖？"])
    assert again.room_id == 10001
