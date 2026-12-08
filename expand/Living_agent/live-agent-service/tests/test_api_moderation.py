"""用户行为风险与管理员审核的 HTTP 接口测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app

ROOM_ID = 10001
SESSION = "session_001"
USER_ID = 20001

HARASSMENT_MESSAGES = ["主播真菜", "主播真菜", "不会玩别玩", "垃圾主播", "主播真菜"]
REPETITIVE_MESSAGES = ["抽奖了吗"] * 4
NORMAL_MESSAGES = ["主播好厉害", "这操作太秀了", "学到了"]

ANALYZE_URL = "/api/v1/moderation/analyze-user"


@pytest.fixture
def client() -> TestClient:
    """带 lifespan 的测试客户端：每个用例都会拿到全新的风险服务与仓库。"""
    with TestClient(app) as test_client:
        yield test_client


def _analyze(client: TestClient, messages: list[str], user_id: int = USER_ID):
    return client.post(
        ANALYZE_URL,
        json={
            "room_id": ROOM_ID,
            "live_session_id": SESSION,
            "user_id": user_id,
            "messages": messages,
        },
    )


# --------------------------------------------------------------------------
# 路由注册
# --------------------------------------------------------------------------

def test_moderation_routes_are_registered() -> None:
    paths = set(app.openapi()["paths"])
    assert "/api/v1/moderation/reviews/{room_id}/{live_session_id}" in paths
    assert "/api/v1/moderation/analyze-user" in paths
    assert "/api/v1/moderation/reviews/{review_id}/decision" in paths


# --------------------------------------------------------------------------
# POST /api/v1/moderation/analyze-user
# --------------------------------------------------------------------------

def test_analyze_user_reports_normal_user(client: TestClient) -> None:
    response = _analyze(client, NORMAL_MESSAGES)
    assert response.status_code == 200

    payload = response.json()
    assert payload["risk_type"] == "NORMAL"
    assert payload["requires_review"] is False
    assert payload["review"] is None
    assert payload["features"]["message_count"] == len(NORMAL_MESSAGES)


def test_analyze_user_detects_repetitive(client: TestClient) -> None:
    payload = _analyze(client, REPETITIVE_MESSAGES).json()

    assert payload["risk_type"] == "REPETITIVE"
    assert payload["probability"] > 0
    assert payload["features"]["same_message_max_repeat"] == 4


def test_analyze_user_creates_review_for_harassment(client: TestClient) -> None:
    payload = _analyze(client, HARASSMENT_MESSAGES).json()

    assert payload["risk_type"] == "HARASSMENT"
    assert payload["severity"] == "HIGH"
    assert payload["requires_review"] is True
    assert payload["review"]["status"] == "PENDING"
    assert payload["review"]["evidence"]


def test_analyze_user_accepts_custom_threshold(client: TestClient) -> None:
    response = client.post(
        ANALYZE_URL,
        json={
            "room_id": ROOM_ID,
            "live_session_id": SESSION,
            "user_id": USER_ID,
            "messages": REPETITIVE_MESSAGES,
            "threshold": 0.70,
        },
    )
    payload = response.json()
    assert payload["threshold"] == 0.70
    assert payload["requires_review"] is True


def test_analyze_user_rejects_empty_messages(client: TestClient) -> None:
    response = _analyze(client, [])
    assert response.status_code == 422


# --------------------------------------------------------------------------
# GET /api/v1/moderation/reviews/{room_id}/{live_session_id}
# --------------------------------------------------------------------------

def test_list_reviews_is_empty_before_any_risk(client: TestClient) -> None:
    response = client.get(f"/api/v1/moderation/reviews/{ROOM_ID}/{SESSION}")
    assert response.status_code == 200
    assert response.json() == []


def test_list_reviews_after_harassment(client: TestClient) -> None:
    _analyze(client, HARASSMENT_MESSAGES)

    response = client.get(f"/api/v1/moderation/reviews/{ROOM_ID}/{SESSION}")
    assert response.status_code == 200

    reviews = response.json()
    assert len(reviews) == 1
    assert reviews[0]["user_id"] == USER_ID
    assert reviews[0]["risk_type"] == "HARASSMENT"
    assert reviews[0]["status"] == "PENDING"


def test_reviews_are_isolated_per_room_and_session(client: TestClient) -> None:
    client.post(
        ANALYZE_URL,
        json={
            "room_id": 10001,
            "live_session_id": "s1",
            "user_id": USER_ID,
            "messages": HARASSMENT_MESSAGES,
        },
    )

    other_session = client.get("/api/v1/moderation/reviews/10001/s2")
    other_room = client.get("/api/v1/moderation/reviews/10002/s1")
    assert other_session.json() == []
    assert other_room.json() == []


# --------------------------------------------------------------------------
# POST /api/v1/moderation/reviews/{review_id}/decision
# --------------------------------------------------------------------------

def test_decision_updates_review_status(client: TestClient) -> None:
    review = _analyze(client, HARASSMENT_MESSAGES).json()["review"]
    review_id = review["review_id"]

    response = client.post(
        f"/api/v1/moderation/reviews/{review_id}/decision",
        json={"status": "APPROVED", "note": "确认违规，人工处理"},
    )
    assert response.status_code == 200

    payload = response.json()
    assert payload["status"] == "APPROVED"
    assert payload["decision_note"] == "确认违规，人工处理"
    # 只记录决策，不产生任何处罚动作
    assert "muted" not in payload

    listed = client.get(f"/api/v1/moderation/reviews/{ROOM_ID}/{SESSION}").json()
    assert listed[0]["status"] == "APPROVED"


def test_decision_supports_watching(client: TestClient) -> None:
    # REPETITIVE 默认概率低于 0.85，用更严格的阈值让「继续观察」级行为也进入审核
    response = client.post(
        ANALYZE_URL,
        json={
            "room_id": ROOM_ID,
            "live_session_id": SESSION,
            "user_id": USER_ID,
            "messages": REPETITIVE_MESSAGES,
            "threshold": 0.70,
        },
    )
    review_id = response.json()["review"]["review_id"]

    decided = client.post(
        f"/api/v1/moderation/reviews/{review_id}/decision",
        json={"status": "WATCHING"},
    )
    assert decided.status_code == 200
    assert decided.json()["status"] == "WATCHING"


def test_decision_rejects_unknown_review(client: TestClient) -> None:
    response = client.post(
        "/api/v1/moderation/reviews/rev_not_exists/decision",
        json={"status": "REJECTED"},
    )
    assert response.status_code == 404


def test_decision_rejects_invalid_status(client: TestClient) -> None:
    review_id = _analyze(client, HARASSMENT_MESSAGES).json()["review"]["review_id"]

    response = client.post(
        f"/api/v1/moderation/reviews/{review_id}/decision",
        json={"status": "MUTED"},
    )
    assert response.status_code == 422
