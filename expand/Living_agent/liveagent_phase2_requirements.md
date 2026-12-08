# LiveAgent 第二阶段需求文档

## 1. 阶段名称

**Phase 2 — Host Copilot：弹幕批量分析与主播洞察**

---

## 2. 背景

LiveAgent 第一阶段已经完成最小 Agent 骨架，核心链路包括：

```text
LiveEvent
    ↓
normalize_event
    ↓
filter_event
    ↓
route_event
    ↓
process / ignore
    ↓
END
```

第一阶段的目标是验证：

- FastAPI 能够接收直播事件
- LiveEvent 数据模型能够统一直播事件格式
- LangGraph 能够正常运行
- State、Node、Edge、Conditional Edge 能够正确工作
- 不需要依赖真实 LLM，也可以运行和测试

第二阶段开始进入真正的主播业务场景。

本阶段不再以“观众问一句、AI 回一句”为核心，而是围绕主播的真实需求设计：

> **从大量实时弹幕中提取主播真正需要关注的信息。**

LiveAgent 在本阶段的定位是：

> **主播的实时直播 Copilot。**

Agent 不需要知道主播当前说了什么，也不依赖 ASR、字幕或视频理解。

本阶段只基于：

- 直播弹幕
- 直播间元数据
- 直播业务事件
- 可选的简单房间统计信息

完成第一版 Audience Intelligence。

---

# 3. 本阶段核心目标

实现以下业务链路：

```text
连续弹幕事件
    ↓
Message Buffer
    ↓
形成分析窗口
    ↓
Batch Analysis
    ↓
┌──────────────────────┐
│ 高频问题聚合          │
│ 热门话题发现          │
│ 异常/重要信息检测     │
└──────────────────────┘
    ↓
Host Insight
    ↓
提供给主播后台
```

最终希望把：

```text
100 条 / 300 条原始弹幕
```

转化为：

```json
{
  "hot_questions": [
    {
      "question": "什么时候抽奖？",
      "count": 23
    }
  ],
  "hot_topics": [
    {
      "topic": "抽奖",
      "score": 0.82
    }
  ],
  "alerts": [
    {
      "type": "AUDIO_ISSUE",
      "message": "大量用户反馈声音偏小",
      "level": "HIGH"
    }
  ],
  "suggestion": "建议先说明抽奖时间，并检查麦克风音量。"
}
```

---

# 4. 本阶段不实现的功能

为了控制范围，本阶段明确不实现：

- ASR / 主播语音识别
- 视频理解 / VLM
- 主播讲话内容总结
- Viewer AI 问答
- RAG
- Vector Database
- 用户长期 Memory
- 礼物智能互动
- 自动禁言
- Human-in-the-loop
- Multi-Agent
- 复杂 Recommendation Engine
- 游戏 API
- 主播画像
- 自动发送 AI 弹幕

这些能力都保留在后续阶段。

---

# 5. 用户角色

本阶段只面向一个核心角色：

## Host / 主播

主播在直播过程中面临的问题：

1. 弹幕数量太多，无法全部阅读
2. 同一个问题会被大量用户重复提问
3. 难以快速判断当前热门话题
4. 少量但重要的信息容易被普通弹幕淹没
5. 无法持续关注直播异常反馈
6. 很难根据大量弹幕快速决定“现在应该回应什么”

LiveAgent 的目标不是替主播直播，而是：

> **降低主播处理观众信息的认知负担。**

---

# 6. 核心功能需求

---

## FR-01 弹幕 Buffer

系统必须能够持续接收 `DANMAKU` 类型的 LiveEvent。

收到弹幕后，不应该立即对每条消息调用 LLM。

需要先进入一个 Room Message Buffer。

Buffer 至少需要按照以下维度隔离：

```text
room_id
live_session_id
```

逻辑上：

```text
room:10001:session:abc
```

拥有自己的消息窗口。

不同直播间、不同直播场次之间的数据不能混合。

---

## FR-02 分析窗口

系统需要支持将一段时间内的弹幕形成 Batch。

MVP 默认建议：

```text
时间窗口：30 秒
```

同时设置：

```text
最大消息数：100
```

触发条件满足任意一个即可：

1. 距离上一次分析已经达到 30 秒
2. Buffer 中有效消息达到 100 条

形成：

```text
MessageBatch
```

例如：

```json
{
  "room_id": 10001,
  "live_session_id": "session_001",
  "window_start": 1780000000000,
  "window_end": 1780000030000,
  "messages": [
    "...",
    "...",
    "..."
  ]
}
```

注意：

Buffer 和分析窗口不是 LangGraph State 的完整长期存储。

---

## FR-03 Cheap Filter

在进入 Batch Analysis 之前，需要进行低成本消息过滤。

过滤逻辑第一版使用纯 Python。

可直接忽略的消息示例：

```text
666
哈哈哈哈
hhh
牛
主播牛
！！！！！！
？？？？？
来了
```

同时应该保留：

- 明确问句
- 有实际语义的陈述
- 故障反馈
- 投诉
- 建议
- 重复出现的关键词
- 疑似重要提醒

Cheap Filter 不调用 LLM。

目标：

> 减少无价值 Token 消耗。

---

# 7. 高频问题聚合

## FR-04 Question Detection

从 Batch 中识别观众问题。

示例：

```text
什么时候抽奖？
主播几点抽奖啊？
抽奖什么时候开始？
今天有抽奖吗？
```

都应该被识别为 Question。

---

## FR-05 Question Clustering

语义相似的问题应该聚合。

上面的四条最终可以归并为：

```json
{
  "canonical_question": "什么时候抽奖？",
  "count": 4,
  "examples": [
    "什么时候抽奖？",
    "主播几点抽奖啊？"
  ]
}
```

要求：

- 不依赖字符串完全相同
- 能处理常见口语化表达
- 第一版允许使用 LLM 进行语义聚合
- 不要求引入 Embedding / Vector DB

---

## FR-06 Hot Question Ranking

每个 Batch 分析后输出 Top N 高频问题。

MVP：

```text
Top 5
```

例如：

```json
[
  {
    "question": "什么时候抽奖？",
    "count": 23,
    "priority": "HIGH"
  },
  {
    "question": "主播用什么键盘？",
    "count": 15,
    "priority": "MEDIUM"
  }
]
```

排序主要依据：

1. 出现次数
2. 最近是否持续出现
3. 是否具有明显主播行动价值

第一版可以主要按 count 排序。

---

# 8. 热门话题发现

## FR-07 Topic Extraction

Agent 需要从 Batch 中识别当前讨论主题。

例如：

```text
新皮肤多少钱？
这个皮肤特效很好看
什么时候出新皮肤
这个英雄加强了吗
新版装备怎么样
```

输出：

```json
[
  {
    "topic": "新皮肤",
    "score": 0.81
  },
  {
    "topic": "版本更新",
    "score": 0.56
  }
]
```

---

## FR-08 Topic 去重

以下结果：

```text
新皮肤
皮肤
新出的皮肤
```

应尽量归并成同一个主题。

第一版不要求复杂的 Topic Model。

优先保持：

- 简单
- 可解释
- 结果稳定

---

# 9. 异常 / 重要信息检测

## FR-09 Alert Detection

系统需要识别对主播有高价值的异常反馈。

第一版至少考虑以下类型：

```text
AUDIO_ISSUE
VIDEO_ISSUE
NETWORK_ISSUE
PRIVACY_RISK
MASS_COMPLAINT
OTHER_IMPORTANT
```

示例：

### AUDIO_ISSUE

```text
没声音
声音太小了
主播麦克风是不是没开
听不清
```

### VIDEO_ISSUE

```text
黑屏了
画面没切回来
游戏画面没了
```

### NETWORK_ISSUE

```text
好卡
卡住了
延迟太高
一直转圈
```

### PRIVACY_RISK

```text
主播你手机号露出来了
刚才身份证是不是显示出来了
屏幕上有你的地址
```

---

## FR-10 Alert Aggregation

不能因为一条：

```text
好卡
```

就直接生成高优先级告警。

需要考虑：

- 相似反馈数量
- 时间窗口
- 反馈增长速度
- 问题严重性

例如：

```text
过去 30 秒：
32 位用户反馈“声音太小”
```

输出：

```json
{
  "type": "AUDIO_ISSUE",
  "level": "HIGH",
  "count": 32,
  "message": "大量用户反馈声音偏小，建议检查麦克风音量。"
}
```

对于：

```text
主播你手机号露出来了
```

即使只有少数消息，也可能直接为 HIGH。

因此：

```text
Frequency
+
Severity
```

都需要考虑。

---

# 10. Host Insight

## FR-11 Insight 聚合

三个分析结果：

```text
Questions
Topics
Alerts
```

最终需要合并为：

```text
HostInsight
```

建议数据结构：

```json
{
  "room_id": 10001,
  "live_session_id": "session_001",
  "window_start": 1780000000000,
  "window_end": 1780000030000,

  "hot_questions": [],

  "hot_topics": [],

  "alerts": [],

  "suggestion": null
}
```

---

## FR-12 Host Suggestion

Agent 可以根据当前分析结果生成一句简短的主播建议。

例如：

```text
建议主播先说明抽奖开始时间，并检查麦克风音量。
```

要求：

- 简短
- 有行动价值
- 不要一次给出很多建议
- 没有明显建议时允许返回 null
- 不要为了“必须生成内容”而编造问题

---

# 11. LangGraph 设计

本阶段需要新增一条 Host Copilot 分析流程。

建议流程：

```text
START
  ↓
load_batch
  ↓
preprocess_messages
  ↓
enough_messages?
  ↓
analyze_batch
  ↓
┌─────────────────────────────┐
│ questions                   │
│ topics                      │
│ alerts                      │
└─────────────────────────────┘
  ↓
build_host_insight
  ↓
END
```

MVP 第一版可以暂时使用一个统一 `analyze_batch` LLM Node。

但是代码结构必须允许未来拆分成：

```text
                    analyze_batch
                         │
        ┌────────────────┼────────────────┐
        ↓                ↓                ↓
question_analyzer   topic_analyzer   alert_analyzer
        │                │                │
        └────────────────┼────────────────┘
                         ↓
                    aggregate
```

第一版不要为了形式强行实现并行 Multi-Agent。

---

# 12. 推荐 State

创建独立的：

```python
class HostCopilotState(TypedDict, total=False):
    room_id: int
    live_session_id: str

    messages: list[str]
    cleaned_messages: list[str]

    hot_questions: list[dict]
    hot_topics: list[dict]
    alerts: list[dict]

    suggestion: str | None

    batch_start: int
    batch_end: int

    error: str | None
```

注意：

`messages`

仅代表：

> 当前分析 Batch

不是整场直播所有消息。

---

# 13. LLM Structured Output

本阶段第一次正式引入 LLM。

LLM 输出必须使用 Structured Output。

推荐 Pydantic Schema：

```python
class HotQuestion(BaseModel):
    question: str
    count: int


class HotTopic(BaseModel):
    topic: str
    score: float


class Alert(BaseModel):
    type: str
    level: str
    count: int
    message: str


class BatchAnalysis(BaseModel):
    hot_questions: list[HotQuestion]
    hot_topics: list[HotTopic]
    alerts: list[Alert]
    suggestion: str | None
```

禁止依赖：

```python
json.loads(llm_text)
```

手动猜测模型 JSON。

优先使用 LangChain / Model 的 structured output 能力。

---

# 14. Prompt 设计原则

Host Copilot 的 System Prompt 必须明确：

> 你是主播的实时直播 Copilot，而不是直播间聊天机器人。

主要职责：

1. 从大量弹幕中筛选主播需要关注的信息
2. 聚合语义相近的问题
3. 提取当前热门话题
4. 识别直播故障、隐私风险或其他高价值提醒
5. 只输出主播具有行动价值的信息
6. 不推测主播正在说什么
7. 不根据弹幕猜测未经确认的直播事实

尤其需要明确：

```text
“观众正在讨论 X”
```

和：

```text
“主播正在讲 X”
```

是不同事实。

如果系统没有主播 Transcript：

不能声称主播正在讲某个主题。

---

# 15. API

第一阶段 `/api/v1/events` 保留。

第二阶段增加：

```http
GET /api/v1/copilot/{room_id}/{live_session_id}
```

作用：

获取当前最新 HostInsight。

返回示例：

```json
{
  "room_id": 10001,
  "live_session_id": "session_001",

  "hot_questions": [
    {
      "question": "什么时候抽奖？",
      "count": 23
    }
  ],

  "hot_topics": [
    {
      "topic": "抽奖",
      "score": 0.83
    }
  ],

  "alerts": [
    {
      "type": "AUDIO_ISSUE",
      "level": "HIGH",
      "count": 31,
      "message": "大量用户反馈声音偏小"
    }
  ],

  "suggestion": "建议说明抽奖时间，并检查麦克风音量。"
}
```

---

# 16. Debug API

开发阶段建议增加：

```http
POST /api/v1/copilot/analyze
```

直接传入一个 Message Batch。

方便不依赖 Java live_app 独立测试 Copilot。

示例：

```json
{
  "room_id": 10001,
  "live_session_id": "session_001",
  "messages": [
    "什么时候抽奖？",
    "几点抽奖啊",
    "声音太小了",
    "听不清",
    "主播麦克风声音太小"
  ]
}
```

返回：

```text
HostInsight
```

这个接口可以标记为：

```text
development only
```

正式环境可以关闭。

---

# 17. Buffer 存储

MVP 有两个选择。

## 开发模式

先使用内存结构：

```python
dict[thread_key, deque]
```

例如：

```text
room:10001:session:abc
```

对应一个 deque。

优点：

- 简单
- 易于测试

---

## 后续生产模式

升级到 Redis：

```text
Redis List / Stream
```

第二阶段可以：

> 先实现内存版本，但 Buffer 抽象必须独立。

推荐：

```text
MessageBuffer
```

接口：

```python
append(...)
get_batch(...)
clear(...)
size(...)
```

未来更换 Redis 时，不影响 Agent Graph。

---

# 18. 去重

直播事件可能因为：

- MQ 重试
- HTTP 重试
- 网络异常

导致重复。

本阶段需要至少支持：

```text
event_id
```

级别的简单去重。

开发环境可以内存实现。

未来 Redis 实现。

---

# 19. 日志

至少记录：

```text
room_id
live_session_id
batch_size
cleaned_batch_size
analysis_duration
hot_question_count
hot_topic_count
alert_count
```

不要记录：

- API Key
- 敏感配置
- 大量完整弹幕内容

Debug 模式允许记录少量 Sample。

---

# 20. LLM Failure Fallback

LLM 分析失败不能导致整个 LiveAgent 服务不可用。

如果：

```text
LLM timeout
LLM rate limit
Structured output parse failure
```

系统应该：

1. 记录 error
2. 返回空 Insight 或上一版 Insight
3. 不影响继续接收直播弹幕
4. 后续 Batch 可以继续分析

也就是说：

> Host Copilot 是旁路能力，不应影响直播主流程。

---

# 21. 第一版模型调用策略

不要：

```text
每条消息调用 LLM
```

必须：

```text
多条弹幕
↓
Batch
↓
一次 LLM
```

MVP：

```text
1 Batch
=
1 次 Batch Analysis
```

后续如果 Prompt 过长，再拆：

```text
Questions Analyzer
Topic Analyzer
Alert Analyzer
```

---

# 22. Token 控制

进入 LLM 前需要限制：

```text
最大消息数
最大字符数
```

建议：

```text
max_messages = 100
```

如果弹幕过长，需要截断或跳过异常大消息。

本阶段不需要复杂 Token Counter。

但必须避免无限增长。

---

# 23. 配置

新增配置：

```text
COPILOT_WINDOW_SECONDS=30

COPILOT_MAX_MESSAGES=100

COPILOT_MIN_MESSAGES=5

COPILOT_TOP_QUESTIONS=5

COPILOT_TOP_TOPICS=5
```

LLM：

```text
OPENAI_API_KEY
OPENAI_MODEL
```

如果项目使用其他兼容模型，也可以抽象为通用模型配置。

---

# 24. 建议项目目录变化

在第一阶段基础上增加：

```text
app/

├── copilot/
│   ├── state.py
│   ├── graph.py
│   ├── nodes.py
│   ├── prompts.py
│   ├── schemas.py
│   └── service.py
│
├── buffer/
│   ├── base.py
│   └── memory_buffer.py
│
└── api/
    └── copilot_routes.py
```

原：

```text
agent/
```

可以继续保留。

如果第一阶段已经将 Graph 放在 `agent/` 中，也可以选择：

```text
agent/
├── event_graph.py
└── copilot/
```

重点不是目录名字，而是：

- Event Input
- Buffer
- Copilot Analysis
- API

职责分离。

---

# 25. 测试要求

至少覆盖以下测试。

---

## Test 1 — Cheap Filter

输入：

```text
666
哈哈哈哈
主播牛
```

预期：

大部分消息被过滤。

---

## Test 2 — Question Detection

输入：

```text
什么时候抽奖？
几点抽奖啊？
今天抽奖吗？
```

预期：

能够识别为 Question。

---

## Test 3 — Question Clustering

输入：

```text
什么时候抽奖？
主播几点抽奖？
抽奖啥时候开始？
```

预期：

聚合为一个高频问题。

count：

```text
3
```

---

## Test 4 — Topic Extraction

输入：

```text
新皮肤好看
新皮肤多少钱
新出的皮肤特效不错
这个版本皮肤不错
```

预期：

Top Topic 至少包含：

```text
新皮肤 / 皮肤
```

---

## Test 5 — Audio Alert

输入至少 10 条：

```text
声音太小
听不清
麦克风没声音
声音好小
```

预期：

生成：

```text
AUDIO_ISSUE
```

Alert。

---

## Test 6 — Privacy Alert

输入：

```text
主播刚才手机号露出来了
```

预期：

即使数量较少，也能够生成高优先级 Privacy Alert。

---

## Test 7 — Low Value Batch

输入：

```text
666
哈哈哈
牛
来了
```

预期：

HostInsight 为空或接近为空。

不能编造：

```text
热门问题
异常
建议
```

---

## Test 8 — Multi Room Isolation

Room 10001：

```text
什么时候抽奖？
```

Room 10002：

```text
声音太小
```

预期：

两个 Room Insight 完全隔离。

---

## Test 9 — Multi Session Isolation

同一个：

```text
room_id = 10001
```

不同：

```text
session_a
session_b
```

Buffer 不能共享。

---

## Test 10 — LLM Error

模拟 LLM timeout。

预期：

- API 不 crash
- Buffer 服务仍然正常
- 返回可控错误或空 Insight

---

# 26. 验收标准

第二阶段完成后，必须能够演示以下流程。

---

## Demo 1

连续发送：

```text
什么时候抽奖？
几点抽奖？
今天抽奖吗？
什么时候开始抽奖？
666
哈哈哈哈
```

经过 Batch 后：

```text
🔥 热门问题

什么时候抽奖？ × 4
```

---

## Demo 2

发送：

```text
声音太小
听不清
麦克风声音好小
主播没声音
```

达到告警条件后：

```text
⚠️ AUDIO_ISSUE

多位观众反馈声音异常，
建议检查麦克风。
```

---

## Demo 3

同时存在：

```text
抽奖问题
+
声音问题
```

输出：

```text
Hot Questions
+
Alerts
+
Suggestion
```

例如：

```text
建议先检查麦克风，再说明抽奖时间。
```

---

# 27. 本阶段最终 Graph 目标

完成后整体架构应至少达到：

```text
                      DANMAKU EVENT
                            │
                            ↓
                      normalize_event
                            │
                            ↓
                       cheap_filter
                            │
                            ↓
                      MessageBuffer
                            │
                            ↓
                    should_analyze?
                       /        \
                     NO          YES
                     ↓            ↓
                    END      build_batch
                                  ↓
                            analyze_batch
                                  ↓
                    ┌─────────────┼─────────────┐
                    ↓             ↓             ↓
              hot_questions   hot_topics      alerts
                    │             │             │
                    └─────────────┼─────────────┘
                                  ↓
                          build_host_insight
                                  ↓
                                 END
```

---

# 28. 本阶段最重要的设计原则

## 原则 1

LiveAgent 第一服务对象：

> 主播。

---

## 原则 2

本阶段分析：

> 观众。

而不是：

> 主播讲话内容。

---

## 原则 3

Agent 可以说：

```text
“观众正在大量讨论抽奖。”
```

但是没有 Transcript 时不能说：

```text
“主播现在正在讲抽奖。”
```

---

## 原则 4

不要每条弹幕调用 LLM。

必须：

```text
Filter
+
Buffer
+
Batch
```

---

## 原则 5

高频不等于重要。

例如：

```text
什么时候抽奖？
```

需要 Frequency。

而：

```text
主播手机号露出来了。
```

需要 Severity。

所以未来 Alert 要考虑：

```text
Frequency
+
Severity
```

---

## 原则 6

主播看到的信息应该：

```text
少
+
重要
+
可行动
```

而不是把 100 条弹幕重新总结成 50 条。

---

# 29. 第二阶段完成后的产品效果

第二阶段完成后，LiveAgent 应该第一次具备真正的产品价值：

```text
Raw Danmaku
     │
     │ 100+
     ↓
LiveAgent
     │
     ↓
Audience Intelligence
     │
     ├── Hot Questions
     ├── Hot Topics
     ├── Alerts
     └── Suggestion
     │
     ↓
Host Copilot
```

核心价值：

> **让主播不再需要从海量弹幕中自己寻找最重要的信息。**

---

# 30. 下一阶段预留

第二阶段完成后，第三阶段可以选择优先实现：

### 方向 A

Host Dashboard

```text
FastAPI
↓
WebSocket
↓
主播实时 Copilot 面板
```

### 方向 B

Java Tool Integration

```text
LiveAgent
↓
Java API
↓
Room / Gift / User / Statistics
```

### 方向 C

Room Memory

```text
多个 Batch
↓
Trend
↓
跨窗口热门问题 / 情绪 / Alert
```

第三阶段建议优先：

> **Room Memory + Trend Analysis**

因为单个 Batch 只能告诉主播：

```text
“现在发生什么”
```

Memory 才能进一步告诉主播：

```text
“最近几分钟正在发生什么变化”
```
