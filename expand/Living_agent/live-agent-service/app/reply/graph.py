"""弹幕自动回复图的组装。

拓扑：

    START → normalize_event → filter_event
              ├─ (条件边) → process_danmaku → END
              └─ (条件边) → ignore_event    → END

checkpointer 只创建一次并在请求间复用——绝不每次 HTTP 调用都重新创建——
因此 checkpoint 状态（每个 thread_id 一个会话）在进程内持续存在。
"""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph

from app.events.models import EventType, LiveEvent
from app.reply.nodes import filter_event, ignore_event, normalize_event, process_danmaku
from app.reply.routers import IGNORE_EVENT, PROCESS_DANMAKU, route_event
from app.reply.state import ReplyState


def _make_checkpointer() -> InMemorySaver:
    """构建一个注册了自定义状态类型的内存 checkpointer。

    ``LiveEvent``（及其 ``EventType`` 字段）会流经 checkpoint，因此必须被
    列入 msgpack 允许清单，避免 langgraph 1.x 的
    “Deserializing unregistered type” 告警。
    """
    serde = JsonPlusSerializer(allowed_msgpack_modules=[EventType, LiveEvent])
    return InMemorySaver(serde=serde)


class ReplyGraph:
    """封装已编译的回复图，对外暴露 ``run``。"""

    def __init__(self, checkpointer: InMemorySaver | None = None) -> None:
        # 默认使用内存 saver；后续可注入 Redis 或 Postgres checkpointer
        self._checkpointer = checkpointer if checkpointer is not None else _make_checkpointer()
        self._graph = self._compile()

    def _compile(self) -> StateGraph:
        workflow = StateGraph(ReplyState)

        workflow.add_node("normalize_event", normalize_event)
        workflow.add_node("filter_event", filter_event)
        workflow.add_node(PROCESS_DANMAKU, process_danmaku)
        workflow.add_node(IGNORE_EVENT, ignore_event)

        workflow.add_edge(START, "normalize_event")
        workflow.add_edge("normalize_event", "filter_event")
        workflow.add_conditional_edges(
            "filter_event",
            route_event,
            {
                PROCESS_DANMAKU: PROCESS_DANMAKU,
                IGNORE_EVENT: IGNORE_EVENT,
            },
        )
        workflow.add_edge(PROCESS_DANMAKU, END)
        workflow.add_edge(IGNORE_EVENT, END)

        return workflow.compile(checkpointer=self._checkpointer)

    async def run(self, event: LiveEvent, thread_id: str) -> ReplyState:
        """在其会话线程内运行一个事件穿过回复图。"""
        config = {"configurable": {"thread_id": thread_id}}
        result = await self._graph.ainvoke({"event": event}, config=config)
        return result  # type: ignore[return-value]
