"""Host Copilot 的 LangGraph 组装。

拓扑（需求文档第 11 / 27 节）：

    START → load_batch → preprocess_messages → (enough?)
              ├─ 是 → analyze_batch → build_host_insight → END
              └─ 否 → build_host_insight → END

两点设计说明：

1. 本图**不挂 checkpointer**。Batch 分析是「输入一批弹幕 → 输出一份洞察」的
   无状态计算，每次运行彼此独立；跨窗口的长期记忆属于后续阶段的 Room Memory。
   这也让 State 里可以放心使用纯 dict / list / str，无需注册自定义序列化类型。

2. 「消息不足」分支直接汇入 ``build_host_insight``（而非 END），
   这样 Debug API 总能拿到结构完整的响应，同时结果一定是空的、绝不编造。
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.copilot.nodes import CopilotNodes
from app.copilot.state import HostCopilotState

LOAD_BATCH = "load_batch"
PREPROCESS_MESSAGES = "preprocess_messages"
ANALYZE_BATCH = "analyze_batch"
BUILD_INSIGHT = "build_host_insight"


def route_after_preprocess(state: HostCopilotState) -> str:
    """条件边：过滤后的有效消息是否足够触发一次分析。"""
    return ANALYZE_BATCH if state.get("has_enough", False) else BUILD_INSIGHT


class HostCopilotGraph:
    """封装已编译的 Host Copilot 图，对外暴露 ``run``。"""

    def __init__(self, nodes: CopilotNodes) -> None:
        self._graph = self._compile(nodes)

    def _compile(self, nodes: CopilotNodes) -> StateGraph:
        workflow = StateGraph(HostCopilotState)

        workflow.add_node(LOAD_BATCH, nodes.load_batch)
        workflow.add_node(PREPROCESS_MESSAGES, nodes.preprocess_messages)
        workflow.add_node(ANALYZE_BATCH, nodes.analyze_batch)
        workflow.add_node(BUILD_INSIGHT, nodes.build_host_insight)

        workflow.add_edge(START, LOAD_BATCH)
        workflow.add_edge(LOAD_BATCH, PREPROCESS_MESSAGES)
        workflow.add_conditional_edges(
            PREPROCESS_MESSAGES,
            route_after_preprocess,
            {
                ANALYZE_BATCH: ANALYZE_BATCH,
                BUILD_INSIGHT: BUILD_INSIGHT,
            },
        )
        workflow.add_edge(ANALYZE_BATCH, BUILD_INSIGHT)
        workflow.add_edge(BUILD_INSIGHT, END)

        return workflow.compile()

    async def run(self, initial_state: HostCopilotState) -> HostCopilotState:
        """运行一次 Batch 分析，返回最终 State。"""
        result = await self._graph.ainvoke(initial_state)
        return result  # type: ignore[return-value]
