"""UserRiskGraph 组装。

拓扑（需求文档第 27 节）：

    START → load_user_window → calculate_behavior_features → (is_risk_candidate?)
              ├─ 否 → END                        （规则未命中，不消耗任何 AI 调用）
              └─ 是 → analyze_user_risk → threshold_check → (requires_review?)
                        ├─ 否 → END              （风险存在但未达阈值，仅记录）
                        └─ 是 → create_review → END

为什么与 RoomCopilotGraph 分开（需求文档第 28 节）：

    RoomCopilotGraph = 群体行为
    UserRiskGraph     = 个体行为

State 更清晰、测试更简单、后续可独立扩展。

与 Room 侧一样，本图**不挂 checkpointer**：每次分析都是无状态计算。
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.moderation.nodes import UserRiskNodes
from app.moderation.state import UserRiskState

LOAD_USER_WINDOW = "load_user_window"
CALCULATE_FEATURES = "calculate_behavior_features"
ANALYZE_USER_RISK = "analyze_user_risk"
THRESHOLD_CHECK = "threshold_check"
CREATE_REVIEW = "create_review"


def route_after_features(state: UserRiskState) -> str:
    """规则预筛：未命中可疑规则就不进入 AI 分析。"""
    return ANALYZE_USER_RISK if state.get("risk_candidate", False) else END


def route_after_threshold(state: UserRiskState) -> str:
    """超过阈值才创建人工审核任务。"""
    return CREATE_REVIEW if state.get("requires_review", False) else END


class UserRiskGraph:
    """封装已编译的用户风险图，对外暴露 ``run``。"""

    def __init__(self, nodes: UserRiskNodes) -> None:
        self._graph = self._compile(nodes)

    def _compile(self, nodes: UserRiskNodes) -> StateGraph:
        workflow = StateGraph(UserRiskState)

        workflow.add_node(LOAD_USER_WINDOW, nodes.load_user_window)
        workflow.add_node(CALCULATE_FEATURES, nodes.calculate_behavior_features)
        workflow.add_node(ANALYZE_USER_RISK, nodes.analyze_user_risk)
        workflow.add_node(THRESHOLD_CHECK, nodes.threshold_check)
        workflow.add_node(CREATE_REVIEW, nodes.create_review)

        workflow.add_edge(START, LOAD_USER_WINDOW)
        workflow.add_edge(LOAD_USER_WINDOW, CALCULATE_FEATURES)
        workflow.add_conditional_edges(
            CALCULATE_FEATURES,
            route_after_features,
            {ANALYZE_USER_RISK: ANALYZE_USER_RISK, END: END},
        )
        workflow.add_edge(ANALYZE_USER_RISK, THRESHOLD_CHECK)
        workflow.add_conditional_edges(
            THRESHOLD_CHECK,
            route_after_threshold,
            {CREATE_REVIEW: CREATE_REVIEW, END: END},
        )
        workflow.add_edge(CREATE_REVIEW, END)

        return workflow.compile()

    async def run(self, initial_state: UserRiskState) -> UserRiskState:
        """运行一次用户风险分析，返回最终 State。"""
        result = await self._graph.ainvoke(initial_state)
        return result  # type: ignore[return-value]
