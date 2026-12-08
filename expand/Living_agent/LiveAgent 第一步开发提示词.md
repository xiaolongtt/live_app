你是一名资深 AI Agent / Python 后端工程师。请帮助我从零创建一个基于 FastAPI + LangGraph 的直播智能 Agent 服务。

## 一、项目背景

我已经有一个 Java 微服务直播项目：

GitHub：
https://github.com/xiaolongtt/live_app

这个项目是一个仿斗鱼直播平台，主要技术栈包括：

- Java 17
- Spring Boot
- Spring Cloud Alibaba
- Dubbo
- RocketMQ
- Redis
- MySQL
- IM 实时消息系统
- 直播服务
- 消息服务
- 礼物服务
- 用户/账户服务

现在我准备在这个 Java 直播系统旁边新增一个独立的 Python AI Agent 服务：

`live-agent-service`

未来整体架构预计是：

Java live_app
→ RocketMQ / Java Agent Bridge
→ FastAPI
→ LangGraph
→ RAG / Memory / Tools
→ HTTP
→ Java Agent API
→ Java 微服务

但是现在不要一次实现整个系统。

当前只完成第一阶段：建立 LiveAgent 的最小可运行骨架。

---

# 二、本阶段目标

实现下面这条最小链路：

直播事件
→ FastAPI `/api/v1/events`
→ Event 校验
→ LangGraph
→ Event Router
→ 简单处理
→ 返回 AgentResult

暂时不要实现：

- Java RocketMQ 接入
- Java Tool Calling
- RAG
- Vector Database
- PostgreSQL
- Redis
- Long-term Memory
- Human-in-the-loop
- Moderator Agent
- Host Copilot
- Multi-Agent
- 礼物业务
- 真正发送直播弹幕
- 复杂 LLM Agent

第一阶段重点是：

**把 Agent Service 的工程结构和 LangGraph 主干建立正确。**

---

# 三、技术要求

使用：

- Python 3.12+
- FastAPI
- Uvicorn
- Pydantic v2
- LangChain
- LangGraph
- python-dotenv 或 pydantic-settings
- httpx
- pytest

依赖管理优先使用：

`pyproject.toml`

代码必须：

- 使用 async/await
- 有完整类型标注
- 模块职责清晰
- 不把所有代码写进一个文件
- 避免过度设计
- 保持后续容易扩展 Tool、RAG、Memory

---

# 四、项目目录

请首先创建类似下面的项目结构：

live-agent-service/

app/
    __init__.py

    main.py

    api/
        __init__.py
        routes.py
        schemas.py

    events/
        __init__.py
        models.py
        handler.py
        filter.py

    agent/
        __init__.py
        state.py
        graph.py
        nodes.py
        routers.py

    config/
        __init__.py
        settings.py

tests/
    test_events.py
    test_graph.py

.env.example
.gitignore
pyproject.toml
README.md

如果你认为个别目录需要微调，可以调整，但必须说明原因。

不要增加当前阶段完全不需要的复杂目录。

---

# 五、首先设计统一 LiveEvent

直播系统以后会产生很多事件，因此 Agent 不应该只接受字符串 message。

创建统一事件模型：

`LiveEvent`

至少包含：

- event_id
- event_type
- room_id
- live_session_id
- user_id
- timestamp
- payload

event_type 第一阶段定义：

- DANMAKU
- GIFT
- USER_ENTER
- USER_LEAVE
- LIVE_START
- LIVE_END

使用 Enum。

例如：

{
  "event_id": "evt_001",
  "event_type": "DANMAKU",
  "room_id": 10001,
  "live_session_id": "session_001",
  "user_id": 20001,
  "timestamp": 1789000000000,
  "payload": {
    "content": "@AI 主播今天几点开始直播？"
  }
}

需要使用 Pydantic 对请求进行校验。

---

# 六、设计 LiveAgentState

创建 LangGraph State。

第一版不要把大量业务数据塞进去。

可以参考：

class LiveAgentState(TypedDict, total=False):
    event: LiveEvent

    event_type: str

    room_id: int
    live_session_id: str
    user_id: int | None

    should_process: bool

    intent: str | None

    response: str | None

    metadata: dict[str, Any]

如果你认为需要调整字段，请解释为什么。

必须牢记：

LangGraph State 只是 Agent 当前工作状态。

不要设计成数据库。

不要保存整个直播间历史弹幕。

---

# 七、设计第一个 LangGraph

第一阶段 Graph 尽量简单：

START
↓
normalize_event
↓
filter_event
↓
route_event
↓
process_danmaku / ignore_event
↓
END

其中：

## normalize_event

负责：

- 从 LiveEvent 中提取 room_id
- live_session_id
- user_id
- event_type
- 做必要标准化

这个 Node 不调用 LLM。

---

## filter_event

第一阶段只处理 DANMAKU。

其他事件暂时：

should_process = false

对于 DANMAKU：

如果满足以下条件之一，可以进入 Agent：

1. 内容包含 `@AI`
2. 内容包含 `@助手`
3. 明显是问句，例如：
   - `?`
   - `？`

其他普通消息暂时忽略。

注意：

这个 Filter 使用纯 Python 实现。

**不要为了判断 `666` 是否需要处理就调用 LLM。**

---

# 八、设计 Event Router

使用 LangGraph Conditional Edge。

逻辑：

如果：

should_process == False

→ ignore_event

如果：

event_type == DANMAKU
并且 should_process == True

→ process_danmaku

未来这里会继续扩展：

DANMAKU
GIFT
LIVE_START
LIVE_END
MODERATION

因此 Router 设计要方便扩展。

---

# 九、实现第一个 process_danmaku

这一阶段先不要做复杂 Agent。

收到：

`@AI 你好`

可以简单返回：

`你好，我是 LiveAgent 直播助手。`

收到：

`@AI 主播今天讲什么？`

第一版可以返回一个占位结果，例如：

`我已经收到你的直播问题，后续会通过直播上下文和 Tool 获取答案。`

目的是验证：

LiveEvent
→ LangGraph
→ Node
→ State
→ Response

整个链路是否工作。

如果你认为有必要，可以提供一个可选的 LLM Node。

但必须做到：

**即使没有配置 OpenAI API Key，项目也可以启动并完成基础测试。**

不要把外部 LLM 作为第一阶段运行的硬依赖。

---

# 十、thread_id 设计

Graph 调用时使用：

thread_id =

`room:{room_id}:session:{live_session_id}`

例如：

`room:10001:session:session_001`

不要只使用 room_id。

原因：

同一个直播间每天可能多次直播，每一次直播应该拥有独立 Agent Session。

第一阶段可以使用：

InMemorySaver

作为 LangGraph checkpointer。

请把 Checkpointer 的创建位置设计合理，不要每次 HTTP 请求重新创建。

---

# 十一、FastAPI API

创建接口：

POST `/api/v1/events`

输入：

LiveEvent

内部调用：

event_handler
→ graph.ainvoke(...)

输出统一格式，例如：

{
  "success": true,
  "event_id": "evt_001",
  "processed": true,
  "response": "你好，我是 LiveAgent 直播助手。",
  "thread_id": "room:10001:session:session_001"
}

普通消息：

{
  "success": true,
  "event_id": "evt_002",
  "processed": false,
  "response": null,
  "thread_id": "room:10001:session:session_001"
}

另外添加：

GET `/health`

返回：

{
  "status": "ok"
}

---

# 十二、事件处理层

不要让 FastAPI Controller 直接堆积 LangGraph 逻辑。

推荐：

routes.py
↓
event_handler
↓
graph

类似：

async def handle_event(event: LiveEvent) -> AgentResult:
    ...

API 层只负责：

- 接收请求
- 参数校验
- 调用 service/handler
- 返回结果

Agent 逻辑必须放到 agent/ 中。

---

# 十三、配置

使用 `pydantic-settings` 管理配置。

至少支持：

APP_NAME
APP_ENV
LOG_LEVEL

预留：

OPENAI_API_KEY
OPENAI_MODEL

但是 OPENAI_API_KEY 当前不能是启动必需项。

提供 `.env.example`。

不要提交真实 API Key。

---

# 十四、日志

加入基本日志。

至少记录：

- event_id
- event_type
- room_id
- live_session_id
- processed
- LangGraph 执行异常

不要在日志中输出敏感配置和 API Key。

---

# 十五、异常处理

至少处理：

1. 非法 Event
2. DANMAKU payload 没有 content
3. LangGraph 运行异常
4. 未支持的 event_type
5. 内部未知异常

但是不要为了“健壮性”创建几十个异常类。

保持 MVP 简洁。

---

# 十六、测试

至少写以下 pytest 测试。

### Test 1

输入：

{
  "event_type": "DANMAKU",
  "content": "666"
}

预期：

processed = false

---

### Test 2

输入：

`@AI 你好`

预期：

processed = true

存在 response。

---

### Test 3

输入：

`主播什么时候开播？`

预期：

processed = true

因为包含问号。

---

### Test 4

输入：

GIFT

预期：

当前版本 processed = false

不能导致程序异常。

---

### Test 5

验证：

room_id = 10001
live_session_id = session_001

产生：

thread_id =
`room:10001:session:session_001`

---

# 十七、README

README 至少说明：

## LiveAgent 是什么

这是一个为 Java 直播平台提供 AI Agent 能力的独立 Python 服务。

## 当前阶段

当前只完成：

Event Input
→ Filter
→ LangGraph
→ Basic Response

## Future Roadmap

后续计划：

Phase 2
Intent Classification

Phase 3
Java Tool Calling

Phase 4
RAG

Phase 5
Room Memory

Phase 6
Host Copilot

Phase 7
Moderation + Human-in-the-loop

---

# 十八、编码原则

特别注意以下原则。

### 原则 1

不要把业务逻辑全部写到 `main.py`。

### 原则 2

不要第一版就设计 Multi-Agent。

当前只有一个：

`LiveAgentGraph`

### 原则 3

不要所有消息都调用 LLM。

Filter 必须优先使用普通 Python。

### 原则 4

不要让 LangGraph State 保存整个直播历史。

### 原则 5

不要直接连接 Java 项目的 MySQL。

未来业务数据必须通过 Java API / Tool 获取。

### 原则 6

不要现在实现不存在的复杂功能。

优先得到一个：

**简单、干净、可以运行、可以测试的最小版本。**

---

# 十九、开发顺序

请严格按照下面顺序实现，并在每一步向我解释为什么这么设计。

Step 1：
创建项目和依赖。

Step 2：
创建 LiveEvent / EventType 数据模型。

Step 3：
创建 LiveAgentState。

Step 4：
实现 normalize_event。

Step 5：
实现 filter_event。

Step 6：
实现 Router。

Step 7：
实现 process_danmaku / ignore_event。

Step 8：
组装 StateGraph。

Step 9：
加入 InMemorySaver。

Step 10：
实现 FastAPI `/api/v1/events`。

Step 11：
实现 `/health`。

Step 12：
增加 pytest。

Step 13：
运行测试并修复错误。

Step 14：
运行项目并给出 curl 测试示例。

---

# 二十、最终交付要求

完成后请给我：

1. 完整项目目录树
2. 每个核心文件的职责
3. 完整可运行代码
4. pyproject.toml
5. .env.example
6. README
7. pytest 测试
8. 启动命令
9. curl 示例
10. 一条事件从 HTTP 进入 LangGraph 到返回结果的完整执行流程
11. 当前架构有哪些地方是为了下一阶段 Tool Calling 预留的

同时指出：

- 哪些 Node 是纯 Python
- 哪些地方未来才需要 LLM
- 哪些地方未来接 Java Tool
- 哪些地方未来接 Redis
- 哪些地方未来接 RAG

不要在当前阶段提前实现这些未来功能。

最终目标是得到一个：

**能够真正运行的 LiveAgent v0.1 骨架，而不是一个功能很多但无法稳定运行的 Demo。**