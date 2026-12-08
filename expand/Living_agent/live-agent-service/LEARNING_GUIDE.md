# LiveAgent Service 学习指南

> 这份文档的目标：让你**从零到能改代码**地掌握整个项目。
> 它不是 API 手册（那是 `README.md`），而是一份**带路线的教材**。

---

## 目录

- [0. 怎么用这份文档](#0-怎么用这份文档)
- [1. 先建立心智模型](#1-先建立心智模型)
- [2. 跑起来：环境与三条命令](#2-跑起来环境与三条命令)
- [3. 分层架构逐个击破](#3-分层架构逐个击破)
- [4. LangGraph 在本项目里的真实用法](#4-langgraph-在本项目里的真实用法)
- [5. 追踪一条弹幕的完整旅程](#5-追踪一条弹幕的完整旅程)
- [6. 核心算法与规则（可解释性详解）](#6-核心算法与规则可解释性详解)
- [7. 关键设计决策与权衡](#7-关键设计决策与权衡)
- [8. 测试导读](#8-测试导读)
- [9. 动手练习](#9-动手练习)
- [10. 排错手册](#10-排错手册)
- [11. 下一步扩展点](#11-下一步扩展点)

---

## 0. 怎么用这份文档

不同目标走不同路线，**不要从头顺读**：

| 你的目标 | 建议路线 | 预计耗时 |
| --- | --- | --- |
| **只想跑起来看看** | §2 → §5 | 30 分钟 |
| **要接手维护** | §1 → §2 → §3 → §7 → §8 → §10 | 半天 |
| **要加新功能** | §1 → §3 → §4 → §6 → §9 → §11 | 1~2 天 |
| **想学 LangGraph 工程化** | §4 → §5 → §7 | 2 小时 |
| **想理解「AI 怎么不闯祸」** | §6 → §7 → §8 | 2 小时 |

配套材料：

- `README.md` —— 交付说明、API、配置、Demo（**当手册查**）
- `liveagent_phase2_execution_requirements.md` —— 需求原文（**当验收标准查**）
- 源码注释 —— 全部中文，关键决策都写了「为什么」

---

## 1. 先建立心智模型

### 1.1 一句话定位

> 这是一个**独立于 Java 直播平台的 Python AI 服务**：直播弹幕从 HTTP 进来，
> 经过两条分析流水线，最终产出**给主播的一份洞察**和**给管理员的一份风险审核任务**。

### 1.2 两条业务线（务必先分清）

这是理解整个项目最重要的一件事。项目里有**两个服务对象**，走**两条完全独立的流水线**：

```
                    DANMAKU 事件
                         │
         ┌───────────────┴───────────────┐
         ↓                               ↓
   ┌──────────────┐              ┌──────────────────┐
   │  房间群体分析 │              │   用户个体风险    │
   │  (copilot)   │              │   (moderation)   │
   └──────────────┘              └──────────────────┘
   分析对象：一场直播的弹幕        分析对象：同一个人的行为序列
   隔离键：room + session         隔离键：room + session + user
   产出：HostInsight              产出：UserRiskAnalysis + ModerationReview
   消费者：主播                    消费者：管理员
   图：RoomCopilotGraph           图：UserRiskGraph
```

**为什么必须分开？**
「房间整体在聊什么」和「某个人是不是在捣乱」是两个完全不同的问题：
前者是**聚合统计**，后者是**个体行为判定**。混在一起会让 State 混乱、测试难写、
也无法独立演进（需求文档第 28 节）。

### 1.3 总架构图

```
┌─────────────────────────────────────────────────────────────────┐
│  HTTP 层                    app/api/                            │
│  /health  /events  /copilot/*  /moderation/*                    │
└───────────────────────────┬─────────────────────────────────────┘
                            │ 依赖注入（app/api/dependencies.py）
┌───────────────────────────▼─────────────────────────────────────┐
│  编排层                                                          │
│  EventDispatcher（app/events/dispatcher.py）                    │
│    ├─ 主链路 → ReplyService        弹幕自动回复                 │
│    ├─ 旁路 A → CopilotService      房间群体分析                 │
│    └─ 旁路 B → ModerationService   用户行为风险                 │
└───────────┬─────────────────────────────┬───────────────────────┘
            │                             │
┌───────────▼──────────────┐  ┌───────────▼───────────────────────┐
│  copilot/  (RoomCopilot) │  │  moderation/  (UserRisk)          │
│  state/graph/nodes       │  │  state/graph/nodes/rules          │
│  service                 │  │  repository/service               │
└───────────┬──────────────┘  └───────────┬───────────────────────┘
            │ 调用                        │ 调用
┌───────────▼──────────────┐  ┌───────────▼───────────────────────┐
│  analysis/               │  │  moderation/rules + analyzer      │
│  filter/analyzer/prompts │  │  （行为特征 → 风险分类）           │
└───────────┬──────────────┘  └───────────┬───────────────────────┘
            └─────────────┬───────────────┘
                          ▼
              ┌───────────────────────┐
              │  llm/provider.py      │  共享 LLM 装配
              │  （无 Key → 返回 None）│
              └───────────────────────┘

  存储层：buffer/room_buffer.py（房间） + buffer/user_buffer.py（用户）
  底座：  events/（LiveEvent 契约、会话键、分发）
```

### 1.4 术语表（读代码前先记住）

| 术语 | 含义 | 出现位置 |
| --- | --- | --- |
| `LiveEvent` | 统一的直播事件输入模型（`event_type` + `payload`） | `events/models.py` |
| **会话键** | `room:{room_id}:session:{live_session_id}`，房间+场次的唯一标识 | `events/keys.py` |
| **用户行为键** | `room:{id}:session:{sid}:user:{uid}` | `events/keys.py` |
| `Batch` | 一个分析窗口内的消息集合（30 秒或 100 条形成一批） | `copilot/service.py` |
| **Cheap Filter** | 纯 Python 的低价值弹幕过滤（挡掉 `666`/`哈哈`） | `analysis/filter.py` |
| `HotQuestion` | 聚合后的高频问题（含 `count` / `examples`） | `analysis/schemas.py` |
| `RoomAlert` | 房间告警（声音/画面/网络/隐私/投诉） | `analysis/schemas.py` |
| `HostInsight` | 交给主播的最终洞察 | `copilot/schemas.py` |
| **规则预筛** | 纯 Python 判断「这个用户值不值得调 LLM」 | `moderation/rules.py` |
| `BehaviorFeatures` | 7 项行为特征（消息数/重复率/相似度…） | `moderation/schemas.py` |
| `UserRiskAnalysis` | 单用户风险判断结果（类型/概率/证据/建议） | `moderation/schemas.py` |
| `ModerationReview` | 交给管理员的待审核任务 | `moderation/schemas.py` |
| `checkpointer` | LangGraph 的会话状态持久化机制 | `reply/graph.py` |

### 1.5 目录速查

```
app/
├── main.py          应用装配（lifespan 里创建所有单例）
├── config/          配置（pydantic-settings）
├── api/             HTTP 层：6 个模块，一个业务域一个文件
├── events/          事件契约 + 会话键 + 分发器      ← 共用底座
├── buffer/          两类缓冲区：房间级 / 用户级      ← 存储层
├── llm/             共享 LLM 工厂                    ← 外部依赖
├── analysis/        房间弹幕分析引擎（与业务无关）
├── copilot/         房间群体分析业务
├── moderation/      用户行为风险业务
├── reply/           弹幕自动回复（Phase 1 能力）
```

**记忆锚点**：`api` 是入口，`events` 是底座，`buffer` 是存储，
`analysis`/`moderation` 是智力，`copilot`/`reply` 是业务，`main` 是装配。

---

## 2. 跑起来：环境与三条命令

### 2.1 安装

```bash
cd live-agent-service
python -m venv .venv
.venv\Scripts\activate          # Windows；macOS/Linux 用 source .venv/bin/activate
pip install -e ".[dev]"
```

### 2.2 三条命令（记住这三条就够）

```bash
pytest -q                          # 跑全部 103 个测试
ruff check app tests               # 代码检查
uvicorn app.main:app --reload --port 8000
```

启动后打开 <http://127.0.0.1:8000/docs> —— FastAPI 自动生成了可交互的 OpenAPI 文档，
**这是最快的接口探索方式**。

### 2.3 无 API Key 也能跑（重要设计）

```bash
# 不配置 OPENAI_API_KEY，直接启动即可
uvicorn app.main:app --port 8000
```

启动日志会打印：

```
INFO app.llm.provider 未配置 OPENAI_API_KEY，使用本地实现（不调用 LLM）
```

**原理**：`app/llm/provider.py::build_chat_model()` 在无 Key（或未安装
`langchain-openai`）时返回 `None`，所有分析器工厂据此返回**纯 Python 启发式实现**。
所以：全部测试离线可跑、零 Token 消耗、功能完整可演示。

这带来一个重要学习点：**LLM 在这个项目里是可替换的增强项，不是地基**。

### 2.4 两条最常用的 curl

> ⚠️ Windows PowerShell 直接内联中文会损坏 JSON。把 JSON 写进 UTF-8 文件后用
> `curl --data-binary "@file.json"`，或直接用 `/docs` 页面 / `TestClient`。

```bash
# 房间侧：直接分析一批弹幕
curl -X POST http://127.0.0.1:8000/api/v1/copilot/analyze \
  -H "Content-Type: application/json; charset=utf-8" \
  -d '{"room_id":10001,"live_session_id":"demoA","messages":["什么时候抽奖？","几点抽奖？","抽奖啥时候开始？"]}'

# 用户侧：分析某个用户的行为
curl -X POST http://127.0.0.1:8000/api/v1/moderation/analyze-user \
  -H "Content-Type: application/json; charset=utf-8" \
  -d '{"room_id":10001,"live_session_id":"demoD","user_id":20002,"messages":["主播真菜","主播真菜","不会玩别玩","垃圾主播","主播真菜"]}'
```

预期输出见 `README.md` 的「验收 Demo」章节。

---

## 3. 分层架构逐个击破

按**依赖方向**读（从底座往上层走），这样每一层用到的下层概念你都已经会了。

### 3.1 `config/` —— 配置（5 分钟）

`app/config/settings.py` 用 `pydantic-settings`，环境变量 / `.env` 自动映射
（如 `COPILOT_WINDOW_SECONDS` → `copilot_window_seconds`）。

```python
@lru_cache
def get_settings() -> Settings: ...
```

`lru_cache` 保证**进程内只解析一次**配置。

**要记住的默认值**（贯穿全文）：

| 配置 | 默认 | 作用 |
| --- | --- | --- |
| `COPILOT_WINDOW_SECONDS` | 30 | 房间分析窗口 |
| `COPILOT_MAX_MESSAGES` | 100 | 单批上限 |
| `COPILOT_MIN_MESSAGES` | 3 | 触发分析的最少有效消息 |
| `USER_BEHAVIOR_WINDOW_SECONDS` | 120 | 用户行为窗口 |
| `USER_BEHAVIOR_MAX_MESSAGES` | 20 | 行为窗口条数上限 |
| `SPAM_MESSAGE_COUNT_THRESHOLD` | 8 | 规则预筛：消息数 |
| `REPEAT_COUNT_THRESHOLD` | 3 | 规则预筛：重复次数 |
| `REPEAT_RATIO_THRESHOLD` | 0.6 | 规则预筛：重复率 |
| `MODERATION_AI_THRESHOLD` | 0.85 | 审核阈值 |

### 3.2 `events/` —— 事件契约与底座（20 分钟）

四个文件，四个单一职责：

**(1) `models.py` —— 唯一的输入契约**

```python
class LiveEvent(BaseModel):
    event_id: str
    event_type: EventType          # DANMAKU / GIFT / ...
    room_id: int
    live_session_id: str
    user_id: int | None = None
    timestamp: int                 # 毫秒
    payload: dict[str, Any] = {}   # 刻意保持自由形态
```

**设计要点**：`payload` 为什么不定义成具体类型？因为每种事件 body 不同
（弹幕有 `content`，礼物有礼物信息），且 Java 侧契约未定稿。**避免过度建模**。

代价是：读取 `content` 时必须自己防御，见 `filter.py`。

**(2) `filter.py` —— 读取 payload 的安全入口**

```python
def extract_danmaku_content(event: LiveEvent) -> str | None:
    payload = event.payload or {}
    content = payload.get("content")
    if content is None: return None
    if not isinstance(content, str): return None
    return content
```

**这段代码不"保证" content 存在，而是保证"读取永远不抛异常"**。
Pydantic 只保证 `payload` 是 dict（第一层保证），不保证里面有 `content`
且是 str（第二层，由这段代码手工兜底）。

`should_process_event()` 则是**弹幕回复**的触发过滤（`@AI` / `@助手` / 问句），
注意它和房间分析的 Cheap Filter 是**两个不同的过滤**，不要混淆。

**(3) `keys.py` —— 三层隔离的钥匙**

```python
def build_session_key(room_id, live_session_id) -> str:
    return f"room:{room_id}:session:{live_session_id}"

def build_user_key(room_id, live_session_id, user_id) -> str:
    return f"room:{room_id}:session:{live_session_id}:user:{user_id}"
```

这个键被**四处共用**：房间 Buffer key、用户 Buffer key、LangGraph thread_id、
洞察缓存 key。抽成单一来源，避免格式在多处漂移。

**为什么键里必须有 `live_session_id`？** 同一个房间每天可能播多场，
每场应该是**独立的分析上下文**；只有 room_id 会让两场直播的数据混在一起。

**(4) `dispatcher.py` —— 唯一的编排点**

```python
async def dispatch(self, event: LiveEvent) -> ReplyResult:
    result = await self._reply.handle(event)      # 主链路
    await self._feed_copilot(event)               # 旁路 A
    await self._feed_moderation(event)            # 旁路 B
    return result
```

**关键**：两条旁路都用 `try/except` 包住并只记日志。
这是「**旁路能力不允许打穿主流程**」原则的物理实现（第 7 节会展开）。

### 3.3 `buffer/` —— 存储层（20 分钟）

**(1) `base.py` —— 两个抽象**

```python
class MessageBuffer(ABC):          # 房间级（群体）
    async def append(...) -> bool      # False = event_id 重复
    async def get_batch(..., max_messages) -> list[BufferedMessage]
    async def clear(...)
    async def size(...) -> int

class UserBehaviorBuffer(ABC):     # 用户级（个体）
    async def append(...) -> bool
    async def get_recent_messages(..., max_messages, window_seconds, now)
    async def clear(...)
```

**为什么抽象？** 需求明确要求：未来换 Redis 时 **Graph 与服务层不能改**。
抽象层就是这个承诺的技术保障。

`EventIdSet` 是一个容量受限的「插入顺序集合」（`OrderedDict` 实现），
两个实现共用它做 `event_id` 去重，抵御 MQ / HTTP 重试造成的**重复计数**。

**(2) `room_buffer.py` —— `dict[thread_key, deque]`**

要点：`deque(maxlen=...)` 自动淘汰最旧消息 → 内存不会无限增长。

**(3) `user_buffer.py` —— 多了时间窗口语义**

```python
earliest = now - window_seconds * 1000
recent = [m for m in bucket if m.timestamp >= earliest or m.timestamp <= 0]
```

**这里有个踩过的坑**（见 §7.6）：`now` 来自系统时钟，
所以写入时必须用**接收时刻**而不是上游 `event.timestamp`，否则时钟偏差会把窗口滤空。

### 3.4 `analysis/` —— 房间分析引擎（30 分钟）

这一层**完全不知道 copilot 的存在**，输入一批字符串、输出 `BatchAnalysis`。
未来任何「批量理解弹幕」的场景都能复用。

| 文件 | 职责 |
| --- | --- |
| `schemas.py` | `HotQuestion` / `HotTopic` / `RoomAlert` / `BatchAnalysis` / `Severity` |
| `filter.py` | Cheap Filter（纯 Python） |
| `analyzer.py` | `HeuristicAnalyzer` + `LLMAnalyzer` + `FallbackAnalyzer` + 工厂 |
| `prompts.py` | System Prompt + 拼装用户消息 |

**`analyzer.py` 是本项目最重要的模式样板**，三个类的关系必须吃透：

```python
class BatchAnalyzer(Protocol):        # 协议：只要 used_llm + analyze()
    ...

class HeuristicAnalyzer:              # 确定性实现，默认 + 兜底
    used_llm = False

class LLMAnalyzer:                    # 结构化输出实现
    def _ensure_chain(self):
        self._chain = self._model.with_structured_output(BatchAnalysis)
    async def analyze(self, messages):
        result = await chain.ainvoke([SystemMessage(...), HumanMessage(...)])
        ...

class FallbackAnalyzer:               # 试试 LLM，失败降级
    async def analyze(self, messages):
        try:
            result = await self._primary.analyze(messages)
        except Exception:
            logger.exception("LLM 分析失败，降级为启发式分析")
            return await self._fallback.analyze(messages)

def build_analyzer(settings) -> BatchAnalyzer:
    heuristic = HeuristicAnalyzer(...)
    model = build_chat_model(settings)
    return heuristic if model is None else FallbackAnalyzer(primary=LLMAnalyzer(model), fallback=heuristic)
```

**记住这个三段式**：`协议 → 两个实现 → 降级包装 → 工厂`。
`moderation/analyzer.py` 是同一个模板的复制，读通一个就懂另一个。

`with_structured_output(Schema)` 是 LangChain 的能力：它把 Pydantic 模型转成
JSON Schema 喂给模型，并把返回结果**自动解析并校验**成 Python 对象。
**这就是为什么项目里没有一处 `json.loads(llm_text)`**（需求文档明令禁止）。

### 3.5 `copilot/` —— 房间群体业务（30 分钟）

| 文件 | 职责 |
| --- | --- |
| `schemas.py` | `HostInsight`（对外交付结构） |
| `state.py` | `HostCopilotState`（图的工作内存） |
| `nodes.py` | 4 个节点 |
| `graph.py` | 拓扑组装 + 条件边 |
| `service.py` | 编排：Buffer + 窗口触发 + 洞察缓存 |

**`service.py` 的职责**（最容易看晕的地方，拆开看）：

```python
class CopilotService:
    async def ingest_event(event):        # 收弹幕 → Buffer → 判断是否触发
    async def _should_analyze(key, now):  # 窗口触发逻辑
    async def _analyze_buffer(...):       # 取批 → 分析 → 清 Buffer → 推进窗口
    async def analyze_messages(...):      # 直接分析一批（Debug API 走这里）
    def get_latest(room, session):        # 给 HTTP 层读
```

`_should_analyze` 是需求 FR-02 的落地：

```python
if size >= copilot_max_messages:  return True       # 条数到
anchor = last_analysis_at or window_started_at
return (now - anchor) >= window_seconds * 1000      # 时间到
```

时间来源是**可注入的 `clock`**（`Callable[[], int]`），这让测试可以用假时钟
快进 30 秒，而不必真的 `sleep`。

### 3.6 `moderation/` —— 用户个体风险（45 分钟，本次核心）

9 个文件，按数据流读：

```
schemas.py   数据结构（RiskType / UserRiskAnalysis / ModerationReview ...）
   ↓
rules.py     纯 Python：算行为特征 + 规则预筛（决定"要不要调 LLM"）
   ↓
state.py     UserRiskState（图的工作内存）
   ↓
nodes.py     5 个节点（薄；逻辑在 rules / analyzer / repository）
   ↓
graph.py     UserRiskGraph（两条条件边）
   ↓
analyzer.py  风险分类（启发式 / LLM / 降级）
   ↓
repository.py 审核任务存储（同用户刷新而非堆积）
   ↓
service.py   编排：User Buffer + 触发 + 阈值 + 审核任务
```

**`rules.py` 是这一层的灵魂**，它实现了「规则能做的绝不调 LLM」：

```python
def detect_rule_trigger(features, settings) -> str | None:
    if features.message_count >= settings.spam_message_count_threshold:
        return RULE_MESSAGE_COUNT          # 消息数 >= 8
    if features.same_message_max_repeat >= settings.repeat_count_threshold:
        return RULE_REPEAT_COUNT           # 单条重复 >= 3
    if features.repeat_ratio >= settings.repeat_ratio_threshold:
        return RULE_REPEAT_RATIO           # 重复率 >= 0.6
    return None                            # 未命中 → 整条流水线到此结束
```

### 3.7 `reply/` —— 弹幕自动回复（20 分钟）

Phase 1 的遗留能力，结构最标准，**适合当第一个 LangGraph 样例读**：

```
reply/
├── state.py     ReplyState（TypedDict, total=False）
├── nodes.py     normalize_event / filter_event / process_danmaku / ignore_event
├── routers.py   route_event（条件边函数）
├── graph.py     ReplyGraph（唯一挂了 checkpointer 的图）
├── schemas.py   ReplyResult
└── service.py   ReplyService（会话键 + 跑图 + 组装结果）
```

**它和另两个图最大的区别：挂了 `InMemorySaver` checkpointer。**

```python
serde = JsonPlusSerializer(allowed_msgpack_modules=[EventType, LiveEvent])
return InMemorySaver(serde=serde)
```

为什么必须注册这两个类型？因为它们是**自定义类型**，会流经 checkpoint。
langgraph 1.x 对未注册的自定义类型反序列化会告警（未来版本会直接阻断）。

### 3.8 `llm/` —— 共享 LLM 工厂（10 分钟）

```python
def is_llm_configured(settings) -> bool:
    return bool(settings.openai_api_key) and find_spec("langchain_openai") is not None

def build_chat_model(settings) -> Any | None:
    if not is_llm_configured(settings): return None
    from langchain_openai import ChatOpenAI     # 懒加载
    return ChatOpenAI(model=..., api_key=..., timeout=..., temperature=0.0, max_retries=1)
```

两个要点：
1. **懒加载**：没装 `langchain-openai` 也能启动（`find_spec` 先探测）；
2. **`temperature=0.0`**：分析与风控要的是**稳定可复现**，不是创造力。

### 3.9 `api/` —— HTTP 层（20 分钟）

一个业务域一个文件，全部是「收请求 → 校验 → 委托 → 返回」：

```
health.py      GET  /health
events.py      POST /api/v1/events              → dispatcher.dispatch()
copilot.py     GET  /api/v1/copilot/{room}/{session}
               POST /api/v1/copilot/analyze      （debug）
moderation.py  GET  /api/v1/moderation/reviews/{room}/{session}
               POST /api/v1/moderation/analyze-user       （debug）
               POST /api/v1/moderation/reviews/{id}/decision
dependencies.py  Depends 提供者（集中声明）
schemas.py       仅放纯 API 契约（HealthResponse / AnalyzeRequest / ReviewDecisionRequest）
```

**依赖注入模式**（全项目统一）：

```python
# dependencies.py
def get_copilot_service(request: Request) -> CopilotService:
    return request.app.state.copilot_service

# 路由里
async def get_host_insight(room_id: int, live_session_id: str,
                           service: CopilotService = Depends(get_copilot_service)):
```

`request.app.state.*` 的东西都是 **lifespan 里只创建一次**的。
好处：请求间共享同一份 Buffer / 缓存；测试时可 `app.dependency_overrides` 替换。

**404 vs 空列表的语义区分**（写在注释里的小细节，值得学）：

- `GET /copilot/{room}/{session}` 未分析过 → **404**（还没有产物）
- `GET /moderation/reviews/{room}/{session}` 无任务 → **200 + `[]`**（产物就是"没有"）

### 3.10 `main.py` —— 装配（15 分钟）

**这是唯一的"新对象诞生地"**：

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    app.state.copilot_service = build_copilot_service(settings)
    app.state.moderation_service = build_moderation_service(settings)
    app.state.reply_service = ReplyService(ReplyGraph())
    app.state.dispatcher = EventDispatcher(
        app.state.reply_service, app.state.copilot_service, app.state.moderation_service
    )
    yield
```

**为什么必须在 lifespan 里创建？** 因为这些对象持有**有状态的资源**：
消息 Buffer、洞察缓存、审核仓库、checkpointer。若每个请求新建，
数据会在请求间丢失（这正是需求强调「不要每次 HTTP 请求重新创建」的原因）。

异常处理也在这里：`ReplyExecutionError → 500`、兜底 `Exception → 500`。

---

## 4. LangGraph 在本项目里的真实用法

### 4.1 五个概念对照代码

| 概念 | 本项目 | 说明 |
| --- | --- | --- |
| **State** | `ReplyState` / `HostCopilotState` / `UserRiskState` | `TypedDict, total=False` |
| **Node** | `nodes.py` 里的函数/方法 | 收 state，返回**局部更新** |
| **Edge** | `add_edge` | 固定连线 |
| **Conditional Edge** | `add_conditional_edges` + 路由函数 | 按 state 动态选下一节点 |
| **Checkpointer** | 仅 `ReplyGraph` 使用 `InMemorySaver` | 按 thread_id 保存会话快照 |

### 4.2 `total=False` 为什么重要

```python
class HostCopilotState(TypedDict, total=False): ...
```

`total=False` 让每个字段可选，于是**每个节点只返回自己负责的字段**：

```python
def preprocess_messages(state):
    ...
    return {"cleaned_messages": cleaned, "has_enough": ...}   # 只返回这两个
```

LangGraph 会把返回的 dict **合并**进全局 state。
如果写成 `total=True`，每个节点都得返回完整 state，代码会迅速失控。

### 4.3 三个图的拓扑对比（重点）

**① ReplyGraph —— 单条事件的线性分流**

```
START → normalize_event → filter_event ─┬→ process_danmaku → END
                                        └→ ignore_event    → END
```

**② RoomCopilotGraph —— 批处理 + 一个门控**

```
START → load_batch → preprocess_messages ─┬→ analyze_batch → build_host_insight → END
                                          └→ build_host_insight → END
                             ↑
                    条件边 route_after_preprocess（has_enough）
```

注意「消息不足」不是走向 `END` 而是**汇入 `build_host_insight`**：

```python
def route_after_preprocess(state) -> str:
    return ANALYZE_BATCH if state.get("has_enough") else BUILD_INSIGHT
```

设计意图：**始终产出一个结构完整的（可能为空的）Insight**，
这样 Debug API 永远有东西可返回，同时"空"本身就传达了"没有值得关注的信息"。

**③ UserRiskGraph —— 两道门控（本项目最有意思的图）**

```
START → load_user_window → calculate_behavior_features ─┬→ analyze_user_risk → threshold_check ─┬→ create_review → END
                                                        └→ END                                  └→ END
                                            ↑ 门控1：规则预筛                     ↑ 门控2：概率阈值
```

两道门控的意义：

- **门控 1（规则）**：不命中就不调 LLM → **省 Token**；
- **门控 2（阈值）**：命中了但概率不够 → **不打扰管理员**，只记录。

实现：

```python
workflow.add_conditional_edges(
    CALCULATE_FEATURES,
    route_after_features,
    {ANALYZE_USER_RISK: ANALYZE_USER_RISK, END: END},   # ← 可以映射到 END
)
```

### 4.4 为什么只有 ReplyGraph 用 checkpointer？

| 图 | 用 checkpointer？ | 原因 |
| --- | --- | --- |
| `ReplyGraph` | ✅ | 需要**会话连续性**（同一场直播共享一份会话状态） |
| `RoomCopilotGraph` | ❌ | 每次分析是「输入一批 → 输出一份」的**无状态计算** |
| `UserRiskGraph` | ❌ | 同上 |

不用 checkpointer 的额外好处：State 里可以放心使用纯 `dict/list/str`，
无需注册自定义类型序列化（`RoomAlert`、`HostInsight` 都能以 dict 形式流转）。

### 4.5 节点可以返回异常外的任何东西吗？

看 `CopilotNodes.analyze_batch` 的写法 —— **节点自己吞掉异常**：

```python
try:
    analysis = await self._analyzer.analyze(messages)
    used_llm = bool(getattr(self._analyzer, "used_llm", False))
except Exception as exc:
    logger.exception("Batch 分析失败，返回空结果")
    analysis = BatchAnalysis()          # 空结果
    error = f"{type(exc).__name__}: {exc}"
return {"hot_questions": [...], "error": error, ...}
```

**为什么不让异常抛出去？** 因为这条图是**旁路**。抛异常会打断整条链，
还会让一次 LLM 抖动变成用户可见的 500。旁路的失败必须是"局部降级"。

---

## 5. 追踪一条弹幕的完整旅程

拿这条事件走一遍（**建议对照源码逐步跟**）：

```json
{
  "event_id": "evt_1",
  "event_type": "DANMAKU",
  "room_id": 10001,
  "live_session_id": "session_001",
  "user_id": 20001,
  "timestamp": 1780000000000,
  "payload": { "content": "@AI 你好" }
}
```

### 第 1 步：HTTP 入口

`app/api/events.py::ingest_event`
→ Pydantic 把 body 校验成 `LiveEvent`（非法直接 422，函数体不执行）
→ `Depends(get_dispatcher)` 注入 `EventDispatcher`
→ `dispatcher.dispatch(event)`

### 第 2 步：主链路（回复）

`ReplyService.handle`：
1. `build_session_key(10001, "session_001")` → `"room:10001:session:session_001"`
2. 打日志 `received event: ...`
3. `ReplyGraph.run(event, thread_id=...)`

图内 state 的演变：

```
初始          {"event": LiveEvent(...)}
normalize后   {..., "event_type": "DANMAKU", "room_id": 10001, "live_session_id": "session_001",
                    "user_id": 20001, "metadata": {}}
filter后      {..., "should_process": True}          ← 含 "@AI"
条件边        route_event → "process_danmaku"
process后     {..., "response": "你好，我是 LiveAgent 直播助手。"}
```

4. 从最终 state 读 `should_process` → `processed=True`，`response` → 组装 `ReplyResult`

### 第 3 步：旁路 A（房间群体）

`CopilotService.ingest_event`：
1. 只处理 `DANMAKU` 且有 `content`
2. `buffer.append("room:10001:session:session_001", BufferedMessage(...))`
3. `_should_analyze`？—— 只有 1 条、窗口才开始 → **False** → 返回 `None`

（若积累了 100 条或过了 30 秒，则继续：）

4. `get_batch` 取出窗口消息 → `analyze_messages(...)`
5. `HostCopilotGraph.run(...)`：
   `load_batch`（限条数/截断）→ `preprocess_messages`（Cheap Filter + `has_enough`）
   → `analyze_batch`（**一次** LLM 或启发式）→ `build_host_insight`
6. 缓存 `_latest_insight[key]`、`buffer.clear(key)`、推进窗口、打分析日志

### 第 4 步：旁路 B（用户个体）

`ModerationService.ingest_event`：
1. 写入 `user_key = "room:10001:session:session_001:user:20001"`
2. 取该用户窗口消息 → `calculate_behavior_features` → `detect_rule_trigger`
3. 未命中规则 → 结束（**零 Token**）
4. 命中 → 冷却检查 → `UserRiskGraph.run(...)`：
   `load_user_window` → `calculate_behavior_features` → `analyze_user_risk`
   → `threshold_check` → （达阈值）`create_review`
5. 打日志 `user risk analysis: room_id=... user_id=... rule_trigger=... risk_type=...`

### 第 5 步：返回

`dispatcher.dispatch` 返回主链路的 `ReplyResult`：

```json
{
  "success": true, "event_id": "evt_1", "processed": true,
  "response": "你好，我是 LiveAgent 直播助手。",
  "thread_id": "room:10001:session:session_001"
}
```

**注意**：旁路的结果不出现在这个响应里。主播/管理员通过各自的 GET 接口读取。
这是刻意的——**主链路的响应契约不能被旁路污染**。

### 第 6 步：事后读取

```bash
GET /api/v1/copilot/10001/session_001              # 主播：最新洞察
GET /api/v1/moderation/reviews/10001/session_001   # 管理员：审核任务
POST /api/v1/moderation/reviews/{id}/decision      # 管理员：决策
```

---

## 6. 核心算法与规则（可解释性详解）

这一节全部是**纯 Python**，不涉及 LLM，是理解"系统为什么会这样判断"的关键。

### 6.1 Cheap Filter：判定顺序决定成败

`app/analysis/filter.py::is_low_value()`

判定**严格按这个顺序**，顺序错了就会误伤：

```
① 空/纯空白            → 丢弃
② 纯标点（？？？）      → 丢弃
③ 纯数字（666/233）    → 丢弃
④ 笑声（hhh/哈哈哈）   → 丢弃
⑤ 噪声词表（牛/来了…）  → 丢弃
⑥ 命中故障/风险关键词   → ★ 保留（即使只有 3 个字）
⑦ 命中问句标记/疑问词   → ★ 保留
⑧ 长度 >= 5            → 保留
⑨ 其余短句             → 丢弃
```

**为什么 ⑥ 必须在 ⑧ 之前？** 因为「听不清」（3 字）是**致命反馈**，
但长度不够；如果先判长度就会被误杀，主播永远收不到声音故障告警。

这就是需求里「高频 ≠ 重要」在代码层面的第一次体现。

### 6.2 问题聚类：去停用词求"问题核心"

`app/analysis/analyzer.py::question_key()`

```python
cleaned = _strip_punctuation(text)             # 去标点
for word in _QUESTION_STOPWORDS_SORTED:        # 按长度倒序去停用词
    cleaned = cleaned.replace(word, "")
return cleaned or _strip_punctuation(text)     # 全被去掉则退回原文
```

实测效果：

```
什么时候抽奖？   → 抽奖
主播几点抽奖？   → 抽奖      ← 同一簇！
抽奖啥时候开始？ → 抽奖
```

**注意 `SORTED`（按长度倒序）**：必须先去掉「什么时候」再去「什么」，
否则「什么时候」会被拆成「时 候」，留下残渣。

**这不是语义理解**，而是刻意选择的「可解释 + 结果稳定」方案。
真正的语义聚合交给 LLM（需求 FR-04 允许）。

### 6.3 话题抽取：n-gram 消息支持度

`HeuristicAnalyzer._extract_topics()`

对每条消息：去标点 → 去话题停用词 → 取所有 2/3/4 字子串。
统计每个 n-gram 被**多少条不同消息**包含（不是出现次数），然后：

1. 只保留支持度 ≥ 2 的（只说一次的不算"热门"）
2. **去支配**：若短词被同支持度的长词完全包含，丢弃短词

```python
@staticmethod
def _drop_dominated(candidates):
    # "新皮" ⊂ "新皮肤" 且支持度相同 → 丢弃 "新皮"
```

实测（4 条消息，3 条提到皮肤）：

```
皮肤   support=4  score=1.0     ← Top1
新皮肤 support=2  score=0.5     ← Top2
```

### 6.4 告警定级：Frequency + Severity

`_alert_level(alert_type, count)`：

| 类型 | 规则 | 理由 |
| --- | --- | --- |
| `PRIVACY_RISK` | **≥1 条即 HIGH** | 手机号泄露一条就够严重（Severity 优先） |
| 其他 | ≥3 条 MEDIUM；≥10 条 HIGH | 单条「好卡」不该打扰主播（Frequency 优先） |

`PRIVACY_RISK: 1 → HIGH` 这个特例，就是需求「高频 ≠ 重要」的核心：
**抽奖问题要频次，隐私泄露要严重性**。

同一思路还体现在一个**门槛旁路**上（`copilot/nodes.py`）：

```python
"has_enough": len(cleaned) >= self._min_messages or has_critical_signal(cleaned)
```

只有一条「主播手机号露出来了」时，`min_messages` 门槛会被**高危信号突破**，
立即进入分析。否则这条最该告警的消息反而永远进不来。

### 6.5 行为特征：7 项指标怎么算

`app/moderation/rules.py::calculate_behavior_features()`

| 特征 | 算法 |
| --- | --- |
| `message_count` | 窗口内消息数 |
| `messages_per_minute` | `count / (window_seconds / 60)`（以窗口为分母，不依赖时间戳 → 结果稳定） |
| `duplicate_count` | `count - 不同消息数` |
| `repeat_ratio` | `duplicate_count / count` |
| `similar_message_ratio` | 有"相似同伴"的消息占比 |
| `same_message_max_repeat` | 单条消息最大重复次数 |
| `mention_frequency` | `@` 出现总数 / 消息数 |

**相似度怎么算**（无 Embedding 的轻量方案）：

```python
def _is_similar(left, right) -> bool:
    # 字符 bigram 的 Jaccard 相似度 >= 0.7
    return len(left_grams & right_grams) / len(left_grams | right_grams) >= 0.7
```

阈值 0.7 是**实测校准**出来的：

- 「主播真菜」vs「主播真菜呀」 → 0.75 → 相似 ✓
- 「什么时候抽奖」vs「什么时候开播」 → 0.43 → 不相似 ✓

### 6.6 风险概率模型（启发式版）

`HeuristicUserRiskAnalyzer._classify()` 按**优先级顺序**判定：

```
① 命中广告词        → ADVERTISEMENT   0.92
② 攻击性 >= 2 条    → HARASSMENT      0.75 + 0.04 × 攻击条数（上限 0.95）
③ 攻击性 == 1 条    → ABUSE           0.60   ← 单条不重判
④ 命中挑衅词        → PROVOCATION     0.72
⑤ 重复刷屏          → REPETITIVE      0.55 + 0.35 × 重复率
⑥ 高频发送          → SPAM            0.50 + 0.30 × 频次强度
⑦ 都不命中          → NORMAL          0.05
```

再映射到等级与建议：

```python
severity:  >= 0.85 → HIGH ;  >= 0.60 → MEDIUM ;  else LOW
action:    >= threshold → REVIEW_FOR_MUTE ; >= 0.60 → WATCH ; else IGNORE
```

**②与③的区分是本层的设计精华**：靠「持续性」把
「一时情绪的负面评价」和「持续攻击」分开。

实测校验：

```
["主播真菜","主播真菜","不会玩别玩","垃圾主播","主播真菜"]
  → 攻击性 4 条 → HARASSMENT → 0.75 + 0.16 = 0.91 → HIGH → 超阈值 → 建审核 ✓

["主播真菜"]   （单条）
  → 规则预筛都不命中 → 直接 NORMAL，根本进不了 AI ✓
```

### 6.7 三道防线：为什么 AI 不会误伤用户

| 防线 | 位置 | 作用 |
| --- | --- | --- |
| 规则预筛 | `rules.detect_rule_trigger` | 正常用户**根本不进 AI** |
| 持续性判定 | `analyzer._classify` | 单条负面不给高概率 |
| 阈值门控 | `nodes.threshold_check` | 未达阈值只记录，不打扰管理员 |
| 失败即不判 | `nodes.analyze_user_risk` 的 except | LLM 挂了 → 不产生任何审核 |

---

## 7. 关键设计决策与权衡

这一节是"读懂作者的脑子"，也是面试/评审时最容易被问到的部分。

### 7.1 为什么「规则优先、LLM 兜底增强」？

需求第 43 节原则 2：**规则能完成的事情不要调用 LLM**。

理由：
1. **成本**：把「666」送去 LLM 是纯浪费；
2. **延迟**：规则是微秒级，LLM 是秒级；
3. **确定性**：规则结果可复现、可测试；LLM 有抖动；
4. **可解释**：规则能说出"因为重复率 75%"，这对风控至关重要。

所以项目里 LLM 只出现在**两处**：`analyze_batch` 与 `analyze_user_risk`，
且都在纯 Python 门控之后。

### 7.2 为什么 LLM 不是硬依赖？（三层降级）

```
第 1 层：工厂降级    build_chat_model() 无 Key → None → 直接用启发式
第 2 层：运行时降级  FallbackAnalyzer 捕获 LLM 异常 → 启发式
第 3 层：节点降级    节点 try/except → 空结果 + error 字段
```

效果：**没有 API Key，103 个测试全绿，Demo 全部可跑。**
这让 CI 无需密钥、本地开发无需联网、LLM 故障不导致服务不可用。

### 7.3 为什么房间与用户两条图要分开？

| | 合并成一个图的坏处 | 分开的好处 |
| --- | --- | --- |
| State | 既有群体字段又有个体字段，一半永远是空的 | 各自 State 干净 |
| 触发条件 | 窗口/阈值语义不同，混在一起难以表达 | 各自独立演进 |
| 测试 | 一个用例要准备两套数据 | 可独立单测 |
| 扩展 | 改用户侧要重跑房间侧回归 | 互不影响 |

### 7.4 为什么「超过阈值」不等于「处罚」？

```
AI 分析 → 超过阈值 → ModerationReview(PENDING) → 管理员判断
```

- **误判代价不对称**：漏判一个刷屏用户，主播损失有限；
  误伤一个正常观众（尤其被自动禁言），是产品事故。
- 需求第 23 节**明令禁止**自动处罚，第 43 节原则 5 也强调
  「超过阈值只代表需要人工审核，不代表用户一定违规」。
- 所以本项目里**根本没有 `mute_user` 这个函数**——这是刻意的缺失。

### 7.5 为什么审核任务要「刷新」而不是「堆积」？

`InMemoryModerationReviewRepository.upsert_pending()`：

```python
existing = self._find_pending(room_id, live_session_id, user_id)
if existing is not None:
    return self._refresh(existing, ...)   # 原地刷新
return self._insert(review)               # 首次才新建
```

否则一个持续刷屏的用户会在几分钟内产生几十条重复任务，管理员界面直接瘫痪。

### 7.6 踩坑记录：行为窗口被上游时间戳"吃掉"

**症状**：通过 `/api/v1/events` 投喂的弹幕，风险分析永远不触发；而 Debug API 正常。

**排查**：Debug API 直接传消息数组，不走 Buffer；走 Buffer 的路径里，
`get_recent_messages(now=self._clock())` 用系统时钟过滤，
而消息带的是上游 `event.timestamp`。两者差了几十毫秒到几天不等时，
**整窗消息被过滤干净** → 特征全 0 → 规则不命中 → 静默失效。

**修复**：写入 Buffer 时用**系统接收时刻**记账：

```python
timestamp=current,   # 而不是 event.timestamp or current
```

**教训**：凡是用"当前时间"做窗口的，写入端与读取端必须用**同一个时钟源**。
上游时间戳只能当业务时间，不能当存储时间。

### 7.7 踩坑记录：JSON Schema 的"必填"会反噬

`HotQuestion` 里 `examples: list[str]` 是必填（需求文档这么定义）。
对启发式实现没问题；对 LLM 而言，模型偶尔漏字段会导致结构化输出校验失败。
当前用 `FallbackAnalyzer` 兜住了（降级到启发式），是一个可接受的权衡。
**如果要降低降级率，可以给这类字段加默认值**——但要先确认不违反契约。

### 7.8 为什么注释全是中文且大段解释「为什么」？

代码本身回答"做了什么"，注释回答"**为什么这样做**"：

```python
# 用「系统接收时刻」而非上游 event.timestamp 记账：
# 行为窗口是「最近 N 秒收到的行为」，而上游时间戳可能有偏差
# （时区、重试、离线补发），会让窗口过滤把消息全部滤掉。
```

三个月后回看，你会感谢写注释的自己。

---

## 8. 测试导读

### 8.1 测试文件 ↔ 需求条目映射

需求文档第 40 节要求 17 项测试，全部覆盖：

| # | 测试项 | 位置 |
| --- | --- | --- |
| 1 | Cheap Filter | `test_analysis_filter.py` |
| 2 | Question Detection | `test_analysis.py` |
| 3 | Question Clustering | `test_analysis.py` |
| 4 | Topic Extraction | `test_analysis.py` |
| 5 | AUDIO_ISSUE | `test_analysis.py` |
| 6 | PRIVACY_RISK | `test_analysis.py` |
| 7 | Normal User | `test_user_risk.py` |
| 8 | REPETITIVE | `test_user_risk.py` |
| 9 | SPAM | `test_user_risk.py` |
| 10 | HARASSMENT | `test_user_risk.py` |
| 11 | 单条负面消息不能直接高风险 | `test_user_risk.py` |
| 12 | 超过阈值创建 ModerationReview | `test_user_risk.py` |
| 13 | 低于阈值不创建审核 | `test_user_risk.py` |
| 14 | Multi User Isolation | `test_user_risk.py` |
| 15 | Multi Room Isolation | `test_buffer.py` |
| 16 | Multi Session Isolation | `test_buffer.py` |
| 17 | LLM Error Fallback | `test_user_risk.py` + `test_copilot_api.py` |

另有 `test_events.py`（事件契约/HTTP）、`test_reply.py`（回复图）、
`test_api_moderation.py`（审核接口）。

### 8.2 常用命令

```bash
pytest -q                                          # 全部
pytest tests/test_user_risk.py -v                  # 单个文件
pytest tests/test_user_risk.py::test_spam_user_is_flagged -v   # 单个用例
pytest -q -k "isolation"                           # 按名字筛选
```

### 8.3 夹具怎么用（`tests/conftest.py`）

```python
def test_x(make_live_event):                       # 事件工厂夹具
    event = make_live_event(content="@AI 你好", event_id="e1")

async def test_y(copilot_service):                 # 现成的房间服务
    insight = await copilot_service.analyze_messages(10001, "s1", [...])

async def test_z(moderation_service):              # 现成的风险服务
    result = await moderation_service.analyze_user(10001, "s1", 20001, [...])

def test_k(copilot_settings):                      # 现成的配置对象
    ...
```

**注意**：`make_live_event` 是**工厂夹具**（返回函数），
因为测试需要不同参数的事件；而 `copilot_service` 是**实例夹具**。

### 8.4 怎么测「必然失败」的路径

本项目大量使用**注入一个必败实现**的写法（很值得学）：

```python
class _TimeoutAnalyzer:
    used_llm = False
    async def analyze(self, messages):
        raise TimeoutError("mock LLM timeout")

def _service_with(analyzer, settings) -> ModerationService:
    repository = InMemoryModerationReviewRepository()
    nodes = UserRiskNodes(analyzer, repository, settings=settings)
    return ModerationService(graph=UserRiskGraph(nodes), repository=repository, ...)
```

这样无需真的让 LLM 超时，就能验证降级逻辑。
**可注入的依赖设计，直接决定了可测性。**

### 8.5 测「时间窗口」不靠 sleep

```python
clock = [1_700_000_000_000]
service = build_copilot_service(settings, clock=lambda: clock[0])

await service.ingest_event(...)      # 第 1 条，不触发
clock[0] += 31_000                   # 假时钟快进 31 秒
insight = await service.ingest_event(...)   # 触发！
```

---

## 9. 动手练习

由易到难，建议真的动手做一遍。

### 练习 1（10 分钟）：加一个告警类型

目标：新增 `GAME_BUG` 类型，识别「卡bug了」「游戏挂了」。

1. `app/analysis/schemas.py` 的 `AlertType` 加 `GAME_BUG = "GAME_BUG"`
2. `app/analysis/analyzer.py` 的 `_ALERT_KEYWORDS` 加词表、`_ALERT_MESSAGES` 加文案、
   `_ALERT_ACTIONS` 加动作
3. `app/analysis/filter.py` 的 `_ALERT_KEYWORDS` 也要加（否则短消息会被过滤掉！）
4. 写个测试验证

**会学到的坑**：告警关键词表在**两处**（filter 与 analyzer），漏一处就静默失效。

### 练习 2（15 分钟）：把阈值改成"严格"档

```bash
# 方式 A：改环境变量
MODERATION_AI_THRESHOLD=0.70 uvicorn app.main:app
# 方式 B：debug 接口单次覆盖
curl ... -d '{"room_id":1,"live_session_id":"s","user_id":9,"messages":[...],"threshold":0.70}'
```

然后重跑 Demo C，观察 `requires_review` 从 `false` 变成 `true`。

**会学到的**：阈值是**产品策略**，不是代码逻辑——所以它被做成了配置。

### 练习 3（30 分钟）：加一个新 API

目标：`GET /api/v1/moderation/reviews/{review_id}` 查单条审核任务。

1. `app/api/moderation.py` 加路由，用 `Depends(get_moderation_service)`
2. 调 `service.get_review(review_id)`，`None` → 404
3. 在 `tests/test_api_moderation.py` 加测试

**会学到的**：`api → service → repository` 的清晰分层让新接口几乎零成本。

### 练习 4（1 小时）：给用户风险加一个特征

目标：统计「该用户被多少人 @ 过」——不，简化一点：
**统计该用户消息的平均长度**，并用于区分「短促刷屏」与「长文抱怨」。

1. `BehaviorFeatures` 加 `average_length: float`
2. `calculate_behavior_features` 计算它
3. `state.py` 加字段、`nodes.py` 的 `_features_of` 补上
4. 在 `_classify` 里用上它（例如 SPAM 概率考虑平均长度）
5. 补测试

**会学到的**：新增特征要**贯穿 5 个地方**（schema → rules → state → nodes → analyzer），
这就是为什么 State 用 `total=False`（局部更新）能省很多事。

### 练习 5（2 小时）：把 Buffer 换成 Redis

目标：实现 `RedisMessageBuffer(MessageBuffer)`。

1. 新建 `app/buffer/redis_buffer.py`，实现 `append/get_batch/clear/size`
   （用 Redis List + `LTRIM` 控容量；用 Set + TTL 做去重）
2. 在 `build_copilot_service` 里按配置选择实现
3. 全部测试不改也能过（除 Buffer 专项测试）

**会学到的**：抽象层设计的价值——**Graph 与服务层一行都不用改**。

### 练习 6（进阶）：让审核任务落库

把 `InMemoryModerationReviewRepository` 换成 SQLite 实现，
体会 `repository.py` 这层抽象的意义。

---

## 10. 排错手册

| 症状 | 原因 | 解决 |
| --- | --- | --- |
| PowerShell 里中文 JSON 报 `JSON decode error` | 控制台编码损坏多字节字符 | JSON 写入 UTF-8 文件后 `curl --data-binary "@f.json"`，或用 `/docs` |
| 改了 `.env` 不生效 | `get_settings()` 有 `lru_cache` | 重启进程 |
| 日志里没有 LLM 调用 | 未配 `OPENAI_API_KEY` 或未装 `langchain-openai` | 看启动日志的 `app.llm.provider` 行 |
| `/copilot/...` 返回 404 | 该房间+场次从未分析过 | 先用 `/analyze` 或等窗口触发 |
| 房间分析一直不触发 | 消息不足（`< COPILOT_MIN_MESSAGES`）或窗口未到 | 用 `/analyze`，或调小 `COPILOT_WINDOW_SECONDS` |
| 用户风险一直不触发 | **没命中规则预筛** | 看日志的 `rule_trigger`；确认消息数/重复度达标 |
| 弹幕进不来分析 | 消息被 Cheap Filter 丢掉了 | 用 `is_low_value()` 单独验证；检查关键词表 |
| `ruff check` 报 RUF001/002/003 | 误开了「易混淆字符」规则 | 项目已 `ignore`，别打开 |
| pytest 报 `ModuleNotFoundError: app.buffer.memory_buffer` | 旧路径 | 已重命名为 `room_buffer.py` |

**通用排错姿势**：看日志里的结构化字段。
跑一次请求，日志会打印 `batch_size / cleaned_batch_size / rule_trigger / risk_type ...`
——多数问题看这几个数字就能定位。

---

## 11. 下一步扩展点

| 方向 | 起点文件 | 说明 |
| --- | --- | --- |
| **Human-in-the-loop** | `app/moderation/graph.py` | 用 `interrupt()` 暂停在 `create_review` 后，等管理员 `Command(resume=...)` |
| **真正执行禁言** | `app/moderation/nodes.py` | 新增 `mute_user` Tool，经 HTTP 调 Java IM / Moderation Service |
| **Java Tool Calling** | `app/copilot/nodes.py` | 新增 Tool 节点（禁止直连 Java 的 MySQL，必须走 API） |
| **Redis 化** | `app/buffer/*.py` | 实现两个 Buffer 抽象 |
| **审核落库** | `app/moderation/repository.py` | 实现 SQLite/PostgreSQL 仓库 |
| **Room Memory / 趋势** | `app/copilot/service.py` | 现在只存"最新洞察"，可扩展为跨窗口趋势 |
| **拆分分析节点** | `app/copilot/graph.py` | `analyze_batch` 拆成 question/topic/alert 三个节点再 aggregate |
| **WebSocket 推送** | `app/api/` | 复用 `CopilotService.get_latest` / `ModerationService.list_reviews` |
| **RAG** | `app/analysis/analyzer.py` | 通过 Tool 检索，不要直连向量库 |

---

## 附录 A：一分钟速查卡

```
# 分层（依赖方向：上 → 下）
api → copilot/moderation/reply → analysis/llm/buffer → events

# 键
会话键   room:{room_id}:session:{live_session_id}
用户键   room:{room_id}:session:{live_session_id}:user:{user_id}

# 三张图
ReplyGraph         START → normalize → filter →(条件)→ process/ignore → END     [有 checkpointer]
RoomCopilotGraph   START → load_batch → preprocess →(门控)→ analyze → build_insight → END
UserRiskGraph      START → load_window → features →(门控1)→ analyze → threshold →(门控2)→ review → END

# 触发条件
房间分析   30 秒 或 100 条（且有效消息 ≥ 3）
用户风险   规则命中：消息数 ≥8 或 重复 ≥3 或 重复率 ≥0.6
审核创建   风险概率 ≥ 0.85

# 告警定级
隐私风险     1 条即 HIGH
其他类型     ≥3 MEDIUM，≥10 HIGH

# 风险概率（启发式）
广告 0.92 | 持续攻击 0.75+0.04×条数 | 单条辱骂 0.60
挑衅 0.72 | 重复 0.55+0.35×重复率 | 高频 0.50+0.30×强度 | 正常 0.05

# 三条命令
pytest -q  |  ruff check app tests  |  uvicorn app.main:app --reload
```

## 附录 B：推荐阅读顺序（源码）

```
第 1 遍（30 分钟，建立印象）
  app/main.py
  app/api/events.py
  app/events/dispatcher.py
  app/reply/service.py + graph.py

第 2 遍（1.5 小时，房间侧）
  app/buffer/base.py + room_buffer.py
  app/analysis/schemas.py + filter.py
  app/copilot/service.py → state.py → nodes.py → graph.py
  app/analysis/analyzer.py

第 3 遍（2 小时，用户侧）
  app/buffer/user_buffer.py
  app/moderation/schemas.py → rules.py
  app/moderation/service.py → state.py → nodes.py → graph.py
  app/moderation/analyzer.py → repository.py

第 4 遍（1 小时，工程化）
  app/llm/provider.py
  app/config/settings.py
  app/api/*.py
  tests/conftest.py → tests/test_user_risk.py
```

读完这四遍，你应该能回答：

- 一条弹幕进来后，分别在什么条件下会触发房间分析 / 用户风险分析？
- LLM 挂掉时，系统各层分别怎么降级？
- 为什么要用 `room + session` 而不是 `room` 做键？
- 为什么「重复提问」不直接进审核，而「持续攻击」会？
- 要新增一个风险类型，需要改哪些文件？

---

*本文档随代码演进。若发现代码与文档不一致，**以代码和测试为准**，并顺手修正文档。*
