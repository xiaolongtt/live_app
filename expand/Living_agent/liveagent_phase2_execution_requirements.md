# LiveAgent 第二阶段执行需求文档

## Phase 2 — Host Copilot + Audience Intelligence + User Behavior Risk Detection

---

# 1. 阶段目标

第二阶段的核心目标是让 LiveAgent 从“可以接收直播事件的 LangGraph 骨架”升级为：

> **真正面向主播和管理员的直播 Copilot。**

本阶段重点分析：

- 观众在问什么
- 观众在聊什么
- 直播间是否出现异常反馈
- 哪些用户存在刷屏、重复骚扰、恶意攻击、持续挑衅等风险行为

本阶段不以“观众 AI 问答”为主。

主要服务对象：

```text
主播 Host
+
直播间管理员 Moderator
```

最终系统应能够把大量原始弹幕转化为：

```text
Audience Intelligence
+
User Behavior Risk
```

---

# 2. 核心业务价值

直播过程中主播面临的问题：

1. 弹幕数量过多，无法逐条查看
2. 高频问题重复出现
3. 热门话题难以实时发现
4. 卡顿、黑屏、声音异常等反馈容易被淹没
5. 少量高价值提醒容易错过
6. 某些用户持续刷屏、攻击主播或恶意带节奏
7. 管理员无法人工持续检查所有用户行为

LiveAgent 第二阶段的任务是：

> **从大量弹幕中识别主播和管理员真正值得关注的信息。**

---

# 3. 第二阶段最终能力

第二阶段需要实现四类核心能力：

```text
1. Hot Questions
   高频问题聚合

2. Hot Topics
   热门话题发现

3. Room Alerts
   直播间异常 / 重要提醒

4. User Behavior Risk
   用户行为风险识别
```

最终形成：

```text
                    LiveAgent

          ┌──────────────┼──────────────┐
          ↓              ↓              ↓
    Audience Insight   Room Alerts   User Risk
          │              │              │
          ↓              ↓              ↓
        主播           主播          管理员
```

---

# 4. 本阶段不实现

本阶段暂不实现：

- ASR / 主播语音识别
- 视频理解 / VLM
- 主播语音内容总结
- Viewer AI 问答
- RAG
- Vector Database
- 长期 User Memory
- 自动封禁
- 自动永久禁言
- 自动删除所有风险消息
- Multi-Agent
- 游戏 API
- 礼物个性化互动
- 主播画像
- 复杂推荐系统

---

# 5. 整体数据流

直播弹幕进入系统后：

```text
                         DANMAKU
                            │
                            ↓
                     normalize_event
                            │
                            ↓
                       cheap_filter
                            │
                ┌───────────┴───────────┐
                ↓                       ↓
       Room Message Buffer      User Behavior Buffer
                │                       │
                ↓                       ↓
       room batch ready?        suspicious user?
          /          \             /          \
        NO            YES         NO           YES
        ↓              ↓          ↓             ↓
       END       analyze_room     END     analyze_user_risk
                       │                         │
          ┌────────────┼────────────┐            ↓
          ↓            ↓            ↓       risk_score
      questions      topics       alerts         │
          │            │            │       threshold?
          └────────────┼────────────┘        /        \
                       ↓                  NO          YES
                Host Insight            END           ↓
                                                    create
                                             ModerationReview
                                                    ↓
                                                 管理员
```

---

# 6. LiveEvent 输入

沿用第一阶段统一事件模型。

示例：

```json
{
  "event_id": "evt_10001",
  "event_type": "DANMAKU",
  "room_id": 10001,
  "live_session_id": "session_001",
  "user_id": 20001,
  "timestamp": 1780000000000,
  "payload": {
    "content": "主播声音太小了"
  }
}
```

本阶段重点处理：

```text
DANMAKU
```

---

# 7. Room Message Buffer

## FR-01 Room Buffer

每个直播间、每场直播拥有独立 Buffer。

Key：

```text
room:{room_id}:session:{live_session_id}
```

Buffer 保存：

```python
RoomMessageRecord:
    event_id
    user_id
    content
    timestamp
```

## FR-02 Batch 触发

满足任一条件：

```text
时间窗口 >= 30 秒
```

或：

```text
有效消息 >= 100 条
```

触发一次 Room Batch Analysis。

配置：

```env
COPILOT_WINDOW_SECONDS=30
COPILOT_MAX_MESSAGES=100
COPILOT_MIN_MESSAGES=5
```

---

# 8. Cheap Filter

Cheap Filter 使用纯 Python，不调用 LLM。

优先过滤：

```text
666
哈哈哈哈
hhh
牛
主播牛
来了
！！！！
？？？？
```

保留：

- 问句
- 有实际语义的陈述
- 直播异常反馈
- 投诉
- 建议
- 风险信息
- 疑似重要提醒
- 用户行为分析需要的原始消息

注意：

Room 分析可以过滤低价值消息。

User Behavior Buffer 可以保留更多消息用于行为统计。

---

# 9. 高频问题分析

## FR-03 Question Detection

识别：

```text
什么时候抽奖？
几点抽奖啊？
今天有抽奖吗？
主播什么时候开始抽奖？
```

为问题。

## FR-04 Question Clustering

语义相同的问题合并。

输出：

```json
{
  "question": "什么时候抽奖？",
  "count": 4,
  "examples": [
    "什么时候抽奖？",
    "几点抽奖啊？"
  ]
}
```

MVP 可以使用一次 LLM Structured Output 完成问题识别与问题聚类。

## FR-05 Hot Question Ranking

默认 Top 5。

```python
class HotQuestion(BaseModel):
    question: str
    count: int
    priority: Literal["LOW", "MEDIUM", "HIGH"]
    examples: list[str]
```

---

# 10. 热门话题分析

## FR-06 Topic Extraction

从当前 Batch 中提取热门讨论主题。

例如：

```text
新皮肤
抽奖
游戏版本
设备
```

## FR-07 Topic Schema

```python
class HotTopic(BaseModel):
    topic: str
    score: float
    message_count: int
```

MVP 默认 Top 5。

---

# 11. Room Alert

## FR-08 Alert 类型

至少支持：

```text
AUDIO_ISSUE
VIDEO_ISSUE
NETWORK_ISSUE
PRIVACY_RISK
MASS_COMPLAINT
OTHER_IMPORTANT
```

## FR-09 Alert 示例

### AUDIO_ISSUE

```text
没声音
声音太小
听不清
麦克风是不是没开
```

### VIDEO_ISSUE

```text
黑屏
游戏画面没切回来
画面卡住
```

### NETWORK_ISSUE

```text
卡了
延迟很高
一直转圈
```

### PRIVACY_RISK

```text
手机号露出来了
身份证显示出来了
屏幕上有地址
```

## FR-10 Alert 判断原则

Alert 风险同时考虑：

```text
Frequency
+
Severity
```

例如 32 人反馈“声音太小”属于 Frequency Alert。

而“主播手机号露出来了”即使数量较少，也可能因为 Severity 很高直接进入 Alert。

---

# 12. Host Insight

```python
class HostInsight(BaseModel):
    room_id: int
    live_session_id: str
    window_start: int
    window_end: int
    hot_questions: list[HotQuestion]
    hot_topics: list[HotTopic]
    alerts: list[RoomAlert]
    suggestion: str | None
```

---

# 13. Host Suggestion

Agent 可以生成：

```text
建议先说明抽奖时间，并检查麦克风音量。
```

要求：

- 简短
- 可行动
- 不超过 2 个重点
- 没有明确建议时返回 null
- 不推测主播当前正在说什么
- 不编造直播内容

---

# 14. User Behavior Risk Detection

目标：

> 根据同一个用户一段时间内的多次发言，识别刷屏、重复骚扰、恶意攻击、持续挑衅、广告等行为。

判断对象不是单条消息，而是 User Behavior Sequence。

---

# 15. User Behavior Buffer

## FR-11 User Buffer

每个：

```text
room_id + live_session_id + user_id
```

拥有独立行为窗口。

Key：

```text
room:{room_id}:session:{session_id}:user:{user_id}
```

## FR-12 Window

MVP 默认：

```text
最近 120 秒
```

或：

```text
最近 20 条消息
```

配置：

```env
USER_BEHAVIOR_WINDOW_SECONDS=120
USER_BEHAVIOR_MAX_MESSAGES=20
```

---

# 16. 行为风险类型

禁止使用代码标签 BLACK_FAN，统一采用中性的行为分类：

```text
NORMAL
SPAM
REPETITIVE
HARASSMENT
ABUSE
PROVOCATION
ADVERTISEMENT
```

含义：

```text
SPAM
短时间高频发送大量消息

REPETITIVE
大量重复或高度相似内容

HARASSMENT
持续针对主播或某用户进行骚扰

ABUSE
明显辱骂、攻击

PROVOCATION
持续挑衅、煽动争吵、带节奏

ADVERTISEMENT
广告、导流、垃圾推广

NORMAL
未发现明显风险
```

---

# 17. Rule Pre-Filter

不要所有用户都直接调用 LLM。

先通过普通代码计算行为特征：

```text
message_count
messages_per_minute
duplicate_count
repeat_ratio
similar_message_ratio
same_message_max_repeat
mention_frequency
```

例如：

```text
30 秒发送 >= 10 条
同一句话 >= 3 次
重复率 >= 60%
```

进入 AI Behavior Analysis。

---

# 18. 可疑用户触发规则

MVP 推荐：

```env
SPAM_MESSAGE_COUNT_THRESHOLD=8
REPEAT_COUNT_THRESHOLD=3
REPEAT_RATIO_THRESHOLD=0.6
```

满足任一条件则：

```text
risk_candidate = true
```

再调用 LLM。

---

# 19. AI User Risk Analysis

使用 Structured Output。

```python
class UserRiskAnalysis(BaseModel):
    user_id: int

    risk_type: Literal[
        "NORMAL",
        "SPAM",
        "REPETITIVE",
        "HARASSMENT",
        "ABUSE",
        "PROVOCATION",
        "ADVERTISEMENT"
    ]

    probability: float

    severity: Literal[
        "LOW",
        "MEDIUM",
        "HIGH"
    ]

    reason: str
    evidence: list[str]

    recommended_action: Literal[
        "IGNORE",
        "WATCH",
        "REVIEW_FOR_MUTE"
    ]
```

---

# 20. AI 判断原则

AI 必须基于：

```text
多个发言
+
行为时间分布
+
重复模式
+
上下文语义
```

不能因为“主播真菜”一条消息就直接判断为高风险。

需要区分：

```text
调侃
普通负面评价
持续攻击
恶意骚扰
重复刷屏
```

---

# 21. 风险阈值

主播可以配置 Moderation AI Threshold。

默认：

```env
MODERATION_AI_THRESHOLD=0.85
```

逻辑：

```python
if probability >= moderation_threshold:
    create_moderation_review()
```

---

# 22. 阈值模式

未来 UI 可提供：

```text
宽松 = 0.95
标准 = 0.85
严格 = 0.70
```

MVP 可以先直接保存 float。

---

# 23. 禁止自动高风险处罚

第二阶段绝对禁止：

```text
AI Risk > threshold
↓
自动永久禁言
```

正确流程：

```text
AI分析
↓
超过阈值
↓
ModerationReview
↓
管理员判断
↓
批准 / 忽略 / 继续观察
```

---

# 24. ModerationReview

```python
class ModerationReview(BaseModel):
    review_id: str
    room_id: int
    live_session_id: str
    user_id: int
    risk_type: str
    probability: float
    severity: str
    reason: str
    evidence: list[str]
    recommended_action: str
    status: Literal[
        "PENDING",
        "APPROVED",
        "REJECTED",
        "WATCHING"
    ]
    created_at: int
```

---

# 25. 管理员审核数据

管理员必须看到：

```text
用户
风险概率
风险类型
严重等级
AI理由
最近行为证据
AI建议
```

管理员操作：

```text
禁言
忽略
继续观察
```

第二阶段可以先实现审核数据与 API，真正 mute_user() Tool 后续接 Java。

---

# 26. LangGraph — Room Copilot Graph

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
build_host_insight
  ↓
END
```

第一版 analyze_batch 可以一次 LLM Structured Output 返回：

```text
hot_questions
hot_topics
alerts
suggestion
```

---

# 27. LangGraph — User Risk Graph

建议新增 UserRiskGraph：

```text
START
  ↓
load_user_window
  ↓
calculate_behavior_features
  ↓
is_risk_candidate?
     /       \
   NO         YES
   ↓           ↓
  END     analyze_user_risk
               ↓
        threshold_check
          /         \
        NO           YES
        ↓             ↓
       END     create_review
                      ↓
                     END
```

---

# 28. 为什么两个 Graph 分开

```text
RoomCopilotGraph = 群体行为
UserRiskGraph = 个体行为
```

这样 State 更清晰、测试更简单、后续可独立扩展。

---

# 29. HostCopilotState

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

---

# 30. UserRiskState

```python
class UserRiskState(TypedDict, total=False):
    room_id: int
    live_session_id: str
    user_id: int
    messages: list[str]
    message_count: int
    messages_per_minute: float
    duplicate_count: int
    repeat_ratio: float
    risk_candidate: bool
    risk_type: str | None
    probability: float | None
    severity: str | None
    reason: str | None
    evidence: list[str]
    threshold: float
    requires_review: bool
    review_id: str | None
    error: str | None
```

---

# 31. Prompt 要求

## Room Analysis Prompt

```text
你是主播的实时直播 Copilot。

你的任务不是回复观众，而是帮助主播从大量弹幕中识别：
1. 高频问题
2. 热门话题
3. 直播异常
4. 重要提醒
5. 最有行动价值的建议

你只能描述“观众正在讨论什么”。

如果没有主播语音或字幕，不得声称主播当前正在讲什么。

不要因为少数普通负面评论生成严重告警。
```

## User Risk Prompt

```text
你是直播间用户行为风险分析系统。

你需要分析同一个用户一段时间内的多条发言。

目标是判断该用户是否存在：
- SPAM
- REPETITIVE
- HARASSMENT
- ABUSE
- PROVOCATION
- ADVERTISEMENT

注意：
1. 不要因为单条负面评价就判断为恶意用户
2. 需要重点考虑持续性、重复性、攻击性和上下文
3. 正常调侃不应轻易判高风险
4. 只分析行为，不推断用户身份、人格或动机
5. 输出概率和证据
6. 不直接执行处罚
```

---

# 32. API 需求

保留：

```http
POST /api/v1/events
```

Host Copilot：

```http
GET /api/v1/copilot/{room_id}/{live_session_id}
```

Debug Batch Analysis：

```http
POST /api/v1/copilot/analyze
```

User Risk 查询：

```http
GET /api/v1/moderation/reviews/{room_id}/{live_session_id}
```

单用户风险 Debug：

```http
POST /api/v1/moderation/analyze-user
```

更新审核状态：

```http
POST /api/v1/moderation/reviews/{review_id}/decision
```

支持：

```text
APPROVED
REJECTED
WATCHING
```

第二阶段不真正执行禁言。

---

# 33. Buffer 抽象

```python
class MessageBuffer(Protocol):
    async def append(...)
    async def get_batch(...)
    async def clear(...)
    async def size(...)
```

```python
class UserBehaviorBuffer(Protocol):
    async def append(...)
    async def get_recent_messages(...)
    async def clear(...)
```

MVP 使用 Memory Implementation，后续升级 Redis。

---

# 34. 推荐目录结构

```text
app/

├── api/
│   ├── event_routes.py
│   ├── copilot_routes.py
│   └── moderation_routes.py
│
├── events/
│   ├── models.py
│   ├── handler.py
│   └── filter.py
│
├── copilot/
│   ├── graph.py
│   ├── state.py
│   ├── nodes.py
│   ├── prompts.py
│   ├── schemas.py
│   └── service.py
│
├── moderation/
│   ├── graph.py
│   ├── state.py
│   ├── nodes.py
│   ├── prompts.py
│   ├── schemas.py
│   ├── rules.py
│   ├── service.py
│   └── repository.py
│
├── buffer/
│   ├── room_buffer.py
│   └── user_buffer.py
│
├── llm/
│   └── provider.py
│
└── config/
    └── settings.py
```

---

# 35. LLM Failure Fallback

LLM 失败不能影响：

```text
接收弹幕
直播业务
Buffer
下一批分析
```

Room Analysis 失败：

```text
记录错误 + 保留上一版 Insight 或空 Insight
```

User Risk 分析失败：

```text
不创建处罚任务 + 保留规则层监控
```

宁愿不判，也不要错误地高风险处罚。

---

# 36. 隔离要求

必须保证：

- 多直播间隔离
- 同一直播间不同 live_session_id 隔离
- 不同 user_id 行为 Buffer 隔离

不能把多个用户的消息合并成一个人的行为。

---

# 37. 去重

使用 event_id 防止 MQ 重试或 HTTP 重试造成重复计数。

---

# 38. 配置项

```env
COPILOT_WINDOW_SECONDS=30
COPILOT_MAX_MESSAGES=100
COPILOT_MIN_MESSAGES=5

COPILOT_TOP_QUESTIONS=5
COPILOT_TOP_TOPICS=5

USER_BEHAVIOR_WINDOW_SECONDS=120
USER_BEHAVIOR_MAX_MESSAGES=20

SPAM_MESSAGE_COUNT_THRESHOLD=8
REPEAT_COUNT_THRESHOLD=3
REPEAT_RATIO_THRESHOLD=0.6

MODERATION_AI_THRESHOLD=0.85

OPENAI_API_KEY=
OPENAI_MODEL=
```

---

# 39. 日志要求

Room Analysis：

```text
room_id
session_id
batch_size
cleaned_batch_size
analysis_duration
question_count
topic_count
alert_count
```

User Risk：

```text
room_id
session_id
user_id
message_count
rule_trigger
risk_type
risk_probability
requires_review
```

不要默认打印完整聊天内容。

---

# 40. 测试要求

至少覆盖：

1. Cheap Filter
2. Question Detection
3. Question Clustering
4. Topic Extraction
5. AUDIO_ISSUE
6. PRIVACY_RISK
7. Normal User
8. REPETITIVE
9. SPAM
10. HARASSMENT
11. 单条负面消息不能直接高风险
12. 超过阈值创建 ModerationReview
13. 低于阈值不创建审核
14. Multi User Isolation
15. Multi Room Isolation
16. Multi Session Isolation
17. LLM Error Fallback

---

# 41. 验收 Demo

## Demo A — 高频问题

输入：

```text
什么时候抽奖？
几点抽奖？
抽奖啥时候开始？
```

输出：

```text
🔥 高频问题
什么时候抽奖？ × 3
```

## Demo B — 直播异常

输入：

```text
没声音
听不清
声音太小
```

输出：

```text
⚠️ AUDIO_ISSUE
多位观众反馈声音异常。
```

## Demo C — 用户刷屏

某用户：

```text
抽奖了吗
抽奖了吗
抽奖了吗
抽奖了吗
```

输出：

```text
Risk Type: REPETITIVE
Probability: 0.xx
```

## Demo D — 持续攻击

某用户：

```text
主播真菜
主播真菜
不会玩别玩
垃圾主播
主播真菜
```

示例分析：

```text
HARASSMENT
0.91
HIGH
```

主播阈值：

```text
0.85
```

系统创建：

```text
ModerationReview
```

## Demo E — 管理员审核

管理员看到：

```text
风险用户
风险类型
概率
证据
AI理由
```

然后选择：

```text
APPROVED
REJECTED
WATCHING
```

第二阶段只记录决策，不自动执行 Java 禁言。

---

# 42. 第二阶段最终系统

```text
                       LiveAgent

                Audience Intelligence
                         │
      ┌──────────────────┼──────────────────┐
      ↓                  ↓                  ↓
Hot Questions        Hot Topics          Alerts
      │                  │                  │
      └──────────────────┼──────────────────┘
                         ↓
                   Host Copilot

------------------------------------------------

                 User Behavior Engine
                         │
                   Rule Detector
                         ↓
                 AI Risk Analysis
                         ↓
                Threshold Decision
                         ↓
                 Moderation Review
                         ↓
                    Administrator
```

---

# 43. 本阶段最重要原则

1. AI 主要负责理解、聚合、发现和风险判断，不直接处罚。
2. 规则能完成的事情不要调用 LLM。
3. 风险判断必须分析多次行为，而不是只看单条消息。
4. AI 输出必须带 Probability、Reason、Evidence。
5. 超过阈值只代表需要人工审核，不代表用户一定违规。
6. Agent 不推断用户人格、身份或真实动机，只描述可观察到的直播间行为。

---

# 44. 后续 Phase 3 预留

Phase 3 可继续实现：

```text
Moderation Human-in-the-loop
+
Java mute_user Tool
+
Room Memory
+
Trend Analysis
+
Host Dashboard WebSocket
```

届时：

```text
Risk Review
↓
LangGraph interrupt()
↓
管理员确认
↓
Command(resume=...)
↓
mute_user Tool
↓
Java IM / Moderation Service
```

---

# 45. 第二阶段最终定义

第二阶段完成后，LiveAgent 应具备：

> **实时分析直播间群体弹幕，为主播提供高频问题、热门话题和异常提醒，同时基于用户一段时间内的多次行为识别刷屏、重复骚扰、恶意攻击等风险，并在风险概率超过主播配置阈值后生成管理员审核任务。**
