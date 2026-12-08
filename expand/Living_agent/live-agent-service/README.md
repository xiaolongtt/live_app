# LiveAgent Service

## LiveAgent 是什么

LiveAgent 是为 Java 直播平台（[live_app](https://github.com/xiaolongtt/live_app)）提供 AI Agent 能力的**独立 Python 服务**。

它位于 Java 微服务与 AI 能力之间，未来整体架构为：

```
Java live_app
  → RocketMQ / Java Agent Bridge
    → FastAPI
      → LangGraph
        → RAG / Memory / Tools
          → HTTP
            → Java Agent API
              → Java 微服务
```

## 当前进度

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| Phase 1 | 最小 Agent 骨架：Event Input → Filter → LangGraph → Basic Response | ✅ 完成 |
| Phase 2A | Host Copilot：弹幕批量分析与主播洞察（Audience Intelligence） | ✅ 完成 |
| Phase 2B | User Behavior Risk：用户行为风险识别 + 管理员审核任务 | ✅ 完成 |

### Phase 1（v0.1）

`LiveEvent` 进入 `/api/v1/events`，经 Pydantic 校验、纯 Python 过滤、LangGraph 事件路由与简单处理，返回 `ReplyResult`。

### Phase 2（v0.2）—— Host Copilot + User Behavior Risk

本阶段不再以「观众问一句、AI 回一句」为核心，而是服务于**主播 + 直播间管理员**：

> **从大量弹幕中识别主播和管理员真正值得关注的信息。**

```
                            DANMAKU
                               │
                    ┌──────────┴──────────┐
                    ↓                     ↓
        Room Message Buffer      User Behavior Buffer     （群体 / 个体，互相隔离）
                    │                     │
                    ↓                     ↓
          Hot Questions              规则预筛
          Hot Topics                 （纯 Python）
          Room Alerts                 ↓
                    │           AI 风险分析（Structured Output）
                    ↓                 ↓
              HostInsight        超过阈值？
              → 主播                 ↓
                              ModerationReview → 管理员
```

**Phase 2 明确不实现**：ASR / 视频理解、主播语音总结、Viewer 问答、RAG、向量库、长期 User Memory、自动封禁、自动永久禁言、Multi-Agent、游戏 API、主播画像、复杂推荐系统。

## 技术栈

- Python 3.12+
- FastAPI + Uvicorn
- Pydantic v2 + pydantic-settings
- LangChain + LangGraph（+ langchain-openai，可选）
- httpx
- pytest + pytest-asyncio
- ruff（lint）

## 项目结构

按**职责**分包，而不是按「阶段」分包。Phase 2 的分析能力不再堆在一个目录里：

```
live-agent-service/
├── app/
│   ├── main.py                  # 应用装配：lifespan、异常处理、路由注册
│   │
│   ├── api/                     # ── HTTP 层 ──
│   │   ├── dependencies.py      #   Depends 提供者（集中声明）
│   │   ├── health.py            #   GET  /health
│   │   ├── events.py            #   POST /api/v1/events
│   │   ├── copilot.py           #   GET  /api/v1/copilot/... + debug POST
│   │   ├── moderation.py        #   GET/POST /api/v1/moderation/...
│   │   └── schemas.py           #   出入参契约（复用领域模型）
│   │
│   ├── events/                  # ── 事件契约与分发（共用底座）──
│   │   ├── models.py            #   EventType / LiveEvent
│   │   ├── filter.py            #   回复触发过滤（@AI / 问句）
│   │   ├── keys.py              #   会话键 / 用户行为键
│   │   └── dispatcher.py        #   分发：回复主链路 + 两条分析旁路
│   │
│   ├── buffer/                  # ── 缓冲区（可替换存储）──
│   │   ├── base.py              #   MessageBuffer / UserBehaviorBuffer 抽象
│   │   ├── room_buffer.py       #   房间级（群体）内存实现 + event_id 去重
│   │   └── user_buffer.py       #   用户级（个体）内存实现 + 时间窗口
│   │
│   ├── llm/                     # ── 共享 LLM 能力 ──
│   │   └── provider.py          #   按配置装配 Chat 模型；无 Key 时返回 None
│   │
│   ├── analysis/                # ── 弹幕分析引擎（房间群体，与业务无关）──
│   │   ├── schemas.py           #   HotQuestion / HotTopic / RoomAlert / BatchAnalysis
│   │   ├── filter.py            #   Cheap Filter（纯 Python）
│   │   ├── analyzer.py          #   LLM 结构化输出 + 启发式兜底
│   │   └── prompts.py           #   Room Analysis Prompt
│   │
│   ├── copilot/                 # ── Host Copilot 业务（主播侧）──
│   │   ├── schemas.py           #   HostInsight（对外交付结构）
│   │   ├── state.py             #   HostCopilotState
│   │   ├── graph.py             #   RoomCopilotGraph
│   │   ├── nodes.py             #   4 个图节点
│   │   └── service.py           #   Buffer 编排 + 窗口触发 + 洞察缓存
│   │
│   ├── moderation/              # ── User Behavior Risk（管理员侧）──
│   │   ├── schemas.py           #   RiskType / UserRiskAnalysis / ModerationReview
│   │   ├── rules.py             #   行为特征计算 + 规则预筛（纯 Python）
│   │   ├── prompts.py           #   User Risk Prompt
│   │   ├── analyzer.py          #   LLM 结构化输出 + 启发式兜底
│   │   ├── state.py             #   UserRiskState
│   │   ├── graph.py             #   UserRiskGraph
│   │   ├── nodes.py             #   5 个图节点
│   │   ├── repository.py        #   审核任务仓库（内存实现）
│   │   └── service.py           #   User Buffer 编排 + 阈值判定 + 审核任务
│   │
│   ├── reply/                   # ── 弹幕自动回复（辅助业务）──
│   │   ├── state.py / nodes.py / routers.py / graph.py / schemas.py / service.py
│   │
│   └── config/
│       └── settings.py          # pydantic-settings 配置
├── tests/
│   ├── conftest.py              # 公共夹具
│   ├── test_events.py           # 事件契约 / 过滤 / HTTP 入口
│   ├── test_reply.py            # 弹幕自动回复图
│   ├── test_analysis_filter.py  # Test 1  Cheap Filter
│   ├── test_analysis.py         # Test 2~6 房间批量分析
│   ├── test_buffer.py           # Test 15/16 房间·场次·用户隔离 + 窗口触发
│   ├── test_copilot_api.py      # Copilot API + Test 17 LLM 失败兜底
│   ├── test_user_risk.py        # Test 7~14、17 用户行为风险
│   └── test_api_moderation.py   # 审核任务查询与管理员决策
├── .env.example
├── .gitignore
├── pyproject.toml
└── README.md
```

> 依赖方向是单向的：
> `api → copilot/moderation/reply → analysis/llm/buffer → events`。
> `analysis/` 与 `moderation/` 都不知道彼此存在，未来任何「批量理解弹幕」或
> 「用户行为风险」的场景都能独立复用。

## 快速开始

```bash
# 1. 创建并激活虚拟环境
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

# 2. 安装依赖（含开发依赖）
pip install -e ".[dev]"

# 3. （可选）准备本地配置
copy .env.example .env   # Windows；macOS/Linux 用 cp

# 4. 运行测试
pytest -q

# 5. 启动服务
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

> **无需配置 `OPENAI_API_KEY`**：未配置时 Host Copilot 自动使用纯 Python 启发式分析器，
> 服务可正常启动，全部测试通过，不产生任何 Token 消耗。

## API

### Phase 1

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/v1/events` | 接收直播事件，返回 `ReplyResult` |
| `GET` | `/health` | 存活检查 |

### Phase 2

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/v1/copilot/{room_id}/{live_session_id}` | 读取该房间+场次的最新 `HostInsight`（未分析过 → 404） |
| `POST` | `/api/v1/copilot/analyze` | **development only**：直接分析一批弹幕（可用 `COPILOT_DEBUG_API_ENABLED=false` 关闭） |
| `GET` | `/api/v1/moderation/reviews/{room_id}/{live_session_id}` | 列出该场直播的审核任务（无任务返回空数组） |
| `POST` | `/api/v1/moderation/analyze-user` | **development only**：直接分析某个用户的一批发言 |
| `POST` | `/api/v1/moderation/reviews/{review_id}/decision` | 记录管理员决策：`APPROVED` / `REJECTED` / `WATCHING` |

`GET /api/v1/copilot/10001/session_001` 返回示例：

```json
{
  "room_id": 10001,
  "live_session_id": "session_001",
  "window_start": 1780000000000,
  "window_end": 1780000030000,
  "hot_questions": [
    {
      "question": "什么时候抽奖？",
      "count": 23,
      "priority": "HIGH",
      "examples": ["什么时候抽奖？", "几点抽奖啊？"]
    }
  ],
  "hot_topics": [{ "topic": "抽奖", "score": 0.83, "message_count": 23 }],
  "alerts": [
    {
      "type": "AUDIO_ISSUE",
      "level": "HIGH",
      "count": 31,
      "message": "31 位观众反馈声音异常，建议检查麦克风音量。"
    }
  ],
  "suggestion": "建议先检查麦克风音量，再说明「什么时候抽奖？」。"
}
```

`POST /api/v1/moderation/analyze-user` 返回示例（Demo D）：

```json
{
  "user_id": 20002,
  "risk_type": "HARASSMENT",
  "probability": 0.91,
  "severity": "HIGH",
  "reason": "最近 5 条发言中有 4 条属明显攻击性内容，且针对同一对象持续出现。",
  "evidence": ["主播真菜", "主播真菜", "垃圾主播", "主播真菜"],
  "recommended_action": "REVIEW_FOR_MUTE",
  "threshold": 0.85,
  "requires_review": true,
  "review": { "review_id": "rev_xxx", "status": "PENDING", "..." : "..." }
}
```

---

# Host Copilot（Phase 2 · 房间群体分析）详解

## 1. 为什么需要 Buffer + Batch

原则：**绝不每条弹幕调用一次 LLM**。

```
多条弹幕 → MessageBuffer → 达到窗口条件 → 1 个 Batch → 1 次 LLM 分析
```

- **隔离维度**：`room:{room_id}:session:{live_session_id}`。不同直播间、不同场次的数据绝不混合。
- **触发条件**（任一满足）：距上次分析达 `COPILOT_WINDOW_SECONDS`（默认 30 秒），或 Buffer 达到 `COPILOT_MAX_MESSAGES`（默认 100 条）。
- **去重**：`event_id` 级，抵御 MQ / HTTP 重试造成的重复投递。
- **可替换**：`MessageBuffer` 是抽象接口，未来换 Redis List/Stream 时 Agent Graph 无需改动。

## 2. Cheap Filter（纯 Python，不调 LLM）

进入分析前先用纯 Python 挡掉低价值弹幕，减少 Token 消耗：

| 丢弃 | 保留 |
| --- | --- |
| `666`、`233`（纯数字） | 明确问句（`？` / 疑问词） |
| `哈哈哈哈`、`hhh`（笑声） | 故障反馈（声音 / 画面 / 网络） |
| `主播牛`、`牛`、`来了`（无信息量短句） | 隐私风险提醒 |
| `！！！！！！`（纯标点） | 投诉 / 建议 |
|  | 有实际语义的陈述 |

判定顺序很关键：**故障与风险关键词优先**，所以「听不清」这种仅 3 个字的消息不会被长度规则误杀。

## 3. LangGraph 拓扑

```
START → load_batch → preprocess_messages → (enough?)
          ├─ 是 → analyze_batch → build_host_insight → END
          └─ 否 → build_host_insight → END

condition edge: enough? == False
TRUE  -> analyze_batch
FALSE -> build_host_insight
```

- 该图**不挂 checkpointer**：Batch 分析是无状态计算，每次运行彼此独立（跨窗口记忆属于后续 Room Memory）。
- 「消息不足」分支直接汇入 `build_host_insight`，产出**空 Insight**——结构完整但绝不编造内容。

## 4. 两个分析器 + 自动降级

```
                 ┌─ 配置了 OPENAI_API_KEY ─→ FallbackAnalyzer
分析器装配 ──────┤                              ├─ LLMAnalyzer（Structured Output）
                 │                              └─ HeuristicAnalyzer（兜底）
                 └─ 未配置 ────────────────→ HeuristicAnalyzer
```

- **LLMAnalyzer**：用 LangChain `with_structured_output(BatchAnalysis)`，**禁止** `json.loads(llm_text)` 手工解析；`langchain-openai` 懒加载。
- **HeuristicAnalyzer**：纯 Python，可解释、结果稳定，是默认实现与唯一兜底。
- **FallbackAnalyzer**：LLM 超时 / 限流 / 结构化输出解析失败 → 记录 error → 降级到启发式。
- 即使分析器彻底失败，节点也会捕获异常并产出空洞察：**Host Copilot 是旁路能力，绝不影响弹幕接收主流程**。

## 5. 启发式分析器怎么工作

| 能力 | 做法 |
| --- | --- |
| 问题识别 | 含 `?` / `？` 或疑问词 |
| 问题聚合 | 去掉疑问词/语气词得到「问题核心」，核心相同即归并（`什么时候抽奖？` / `主播几点抽奖？` / `抽奖啥时候开始？` → 抽奖） |
| 话题抽取 | 2~4 字 n-gram 的「消息支持度」，含被同热度长词包含的短词 |
| 告警检测 | 关键词命中 → 按类型聚合计数 → 结合 Frequency 与 Severity 定级 |
| 建议生成 | 最高优先级告警 + 最高频问题 → 一句话；无则返回 `null` |

**告警定级策略（原则 5：高频 ≠ 重要）**：

- 隐私风险类：**1 条即 HIGH**（Severity 优先）
- 频次类（声音 / 画面 / 网络 / 投诉）：≥3 条 MEDIUM，≥10 条 HIGH；单条「好卡」不告警
- 高危信号可以突破最小消息数门槛，立即进入分析

---

# User Behavior Risk（Phase 2）详解

## 1. 与 Host Copilot 的分工

| | Host Copilot | User Behavior Risk |
| --- | --- | --- |
| 分析对象 | **群体**（一场直播的弹幕） | **个体**（同一个用户的行为序列） |
| 隔离键 | `room:{id}:session:{id}` | `room:{id}:session:{id}:user:{uid}` |
| 输出 | `HostInsight` | `UserRiskAnalysis` + `ModerationReview` |
| 消费者 | 主播 | 直播间管理员 |
| LangGraph | `RoomCopilotGraph` | `UserRiskGraph` |

两条流水线完全独立（需求文档第 28 节），State 更清晰、测试更简单、可独立扩展。

## 2. 判定对象是行为序列，不是单条消息

> 不能因为一句「主播真菜」就判定为高风险用户。

行为窗口默认 **最近 120 秒 / 最多 20 条**（`USER_BEHAVIOR_WINDOW_SECONDS` / `USER_BEHAVIOR_MAX_MESSAGES`）。
判定依据是「多条发言 + 时间分布 + 重复模式 + 上下文语义」，并明确区分：

```
调侃 / 普通负面评价 / 持续攻击 / 恶意骚扰 / 重复刷屏
```

## 3. 三级流水线：规则 → AI → 阈值

```
User Behavior Buffer
      ↓
规则预筛（纯 Python，不调 LLM）
      ↓  未命中 → END（零 Token 消耗）
AI 风险分析（Structured Output）
      ↓
阈值判定（MODERATION_AI_THRESHOLD）
      ↓  未达阈值 → END（只记录）
ModerationReview（PENDING）
      ↓
管理员人工判断
```

**规则能做的事情绝不调用 LLM**（第 43 节原则 2）。规则预筛纯代码计算：

| 特征 | 含义 |
| --- | --- |
| `message_count` | 窗口内消息数 |
| `messages_per_minute` | 窗口内平均每分钟发言数 |
| `duplicate_count` / `repeat_ratio` | 完全重复的消息数与占比 |
| `similar_message_ratio` | 高度相似（字符 bigram Jaccard ≥ 0.7）的消息占比 |
| `same_message_max_repeat` | 单条消息最大重复次数 |
| `mention_frequency` | @ 提及频率 |

任一命中即视为风险候选（`SPAM_MESSAGE_COUNT_THRESHOLD` / `REPEAT_COUNT_THRESHOLD` / `REPEAT_RATIO_THRESHOLD`）。

## 4. 行为风险类型

统一采用中性分类，**禁止 `BLACK_FAN` 这类带人格判断的标签**：

| 类型 | 含义 |
| --- | --- |
| `NORMAL` | 未发现明显风险 |
| `SPAM` | 短时间高频发送大量消息 |
| `REPETITIVE` | 大量重复或高度相似内容 |
| `HARASSMENT` | 持续针对主播或某用户进行骚扰 |
| `ABUSE` | 明显辱骂、攻击（单条） |
| `PROVOCATION` | 持续挑衅、煽动争吵、带节奏 |
| `ADVERTISEMENT` | 广告、导流、垃圾推广 |

**ABUSE 与 HARASSMENT 靠「持续性」区分**：单条辱骂只算 ABUSE 且概率不超过 0.60，
≥2 条持续辱骂才升级为 HARASSMENT。

## 5. 概率、严重等级与建议动作

启发式实现给出确定性概率（LLM 模式下由模型输出）：

| 类型 | 概率 |
| --- | --- |
| ADVERTISEMENT | 0.92 |
| HARASSMENT | 0.75 + 0.04 × 攻击性条数（上限 0.95） |
| ABUSE（单条） | 0.60 |
| PROVOCATION | 0.72 |
| REPETITIVE | 0.55 + 0.35 × 重复率 |
| SPAM | 0.50 + 0.30 × 频次强度 |
| NORMAL | 0.05 |

- `severity`：≥0.85 HIGH，≥0.60 MEDIUM，否则 LOW
- `recommended_action`：≥阈值 `REVIEW_FOR_MUTE`，≥0.60 `WATCH`，否则 `IGNORE`

## 6. 绝不自动处罚

```
AI 分析 → 超过阈值 → ModerationReview(PENDING) → 管理员判断
                                                    ↓
                                        APPROVED / REJECTED / WATCHING
```

- 第二阶段**只生成与记录审核任务**，真正的 `mute_user()` Tool 留到后续接 Java IM / Moderation Service；
- 管理员可见：用户、风险概率、风险类型、严重等级、AI 理由、最近行为证据、AI 建议；
- 同一用户重复触发时**刷新既有 PENDING 任务**，不会堆积重复任务。

## 7. LLM 失败怎么办

> 宁愿不判，也不要错误地高风险处罚。

- Room 分析失败 → 记录 error + 空 Insight（或保留上一版）；
- User Risk 失败 → **不创建任何审核任务**，只保留规则层监控；
- 两条旁路都不影响弹幕接收主流程，也不影响下一批分析。

## 8. 隔离要求

必须同时保证三层隔离（第 36 节）：多直播间隔离、同一直播间不同 `live_session_id` 隔离、
不同 `user_id` 行为 Buffer 隔离。

**绝不能把多个用户的消息合并成一个人的行为。**

---

# 验收 Demo（A~E）

```bash
# Demo A：高频问题 → 什么时候抽奖？ × 3
curl -X POST http://127.0.0.1:8000/api/v1/copilot/analyze -H "Content-Type: application/json; charset=utf-8" \
  -d '{"room_id":10001,"live_session_id":"demoA","messages":["什么时候抽奖？","几点抽奖？","抽奖啥时候开始？"]}'

# Demo B：直播异常 → AUDIO_ISSUE
curl -X POST http://127.0.0.1:8000/api/v1/copilot/analyze -H "Content-Type: application/json; charset=utf-8" \
  -d '{"room_id":10002,"live_session_id":"demoB","messages":["没声音","听不清","声音太小"]}'

# Demo C：用户刷屏 → REPETITIVE（概率 0.81，低于阈值，仅记录 + WATCH）
curl -X POST http://127.0.0.1:8000/api/v1/moderation/analyze-user -H "Content-Type: application/json; charset=utf-8" \
  -d '{"room_id":10001,"live_session_id":"demoC","user_id":20001,"messages":["抽奖了吗","抽奖了吗","抽奖了吗","抽奖了吗"]}'

# Demo D：持续攻击 → HARASSMENT / 0.91 / HIGH，超过 0.85 → 创建 ModerationReview
curl -X POST http://127.0.0.1:8000/api/v1/moderation/analyze-user -H "Content-Type: application/json; charset=utf-8" \
  -d '{"room_id":10001,"live_session_id":"demoD","user_id":20002,"messages":["主播真菜","主播真菜","不会玩别玩","垃圾主播","主播真菜"]}'

# Demo E：管理员查看审核任务并决策
curl http://127.0.0.1:8000/api/v1/moderation/reviews/10001/demoD
curl -X POST http://127.0.0.1:8000/api/v1/moderation/reviews/rev_xxx/decision \
  -H "Content-Type: application/json" -d '{"status":"WATCHING","note":"先观察"}'
```

**实测结果**：

```
Demo A → hot_questions: [{"question":"什么时候抽奖？","count":3,"examples":[...]}]，suggestion 已生成
Demo B → alerts: [{"type":"AUDIO_ISSUE","level":"MEDIUM","count":3,...}]
Demo C → risk_type: REPETITIVE, probability: 0.81, action: WATCH, requires_review: false
Demo D → risk_type: HARASSMENT, probability: 0.91, severity: HIGH, requires_review: true + review(PENDING)
Demo E → 审核任务可查，决策 WATCHING 后状态更新（不做任何处罚）
```

> Windows PowerShell 直接内联中文会因控制台编码损坏 JSON，建议把 JSON 写入 UTF-8 文件后
> 用 `curl --data-binary "@file.json"`，或直接用 `tests/` 中的 `TestClient` 用例验证。

# 配置

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `APP_NAME` | 应用名 | `live-agent-service` |
| `APP_ENV` | 环境标识 | `development` |
| `LOG_LEVEL` | 日志级别 | `INFO` |
| `OPENAI_API_KEY` | LLM 密钥，**非必需** | 无 |
| `OPENAI_MODEL` | LLM 模型 | `gpt-4o-mini` |
| `LLM_TIMEOUT_SECONDS` | LLM 超时（秒） | `20` |
| `COPILOT_WINDOW_SECONDS` | Room 分析窗口时长（秒） | `30` |
| `COPILOT_MAX_MESSAGES` | 单批最大消息数（也是 Room Buffer 上限） | `100` |
| `COPILOT_MIN_MESSAGES` | 触发 Room 分析的最少有效消息数 | `3` |
| `COPILOT_TOP_QUESTIONS` | 输出 Top N 高频问题 | `5` |
| `COPILOT_TOP_TOPICS` | 输出 Top N 热门话题 | `5` |
| `COPILOT_BUFFER_MAX_SIZE` | 单房间+场次 Buffer 容量上限 | `500` |
| `COPILOT_DEBUG_API_ENABLED` | 是否挂载 room 侧 debug 接口 | `true` |
| `USER_BEHAVIOR_WINDOW_SECONDS` | 用户行为观察窗口（秒） | `120` |
| `USER_BEHAVIOR_MAX_MESSAGES` | 行为窗口内最多保留的消息数 | `20` |
| `SPAM_MESSAGE_COUNT_THRESHOLD` | 规则预筛：窗口内消息数阈值 | `8` |
| `REPEAT_COUNT_THRESHOLD` | 规则预筛：单条消息最大重复次数阈值 | `3` |
| `REPEAT_RATIO_THRESHOLD` | 规则预筛：重复率阈值 | `0.6` |
| `MODERATION_AI_THRESHOLD` | 风险概率达到该值才创建审核任务 | `0.85` |

> **阈值模式建议**：宽松 `0.95` / 标准 `0.85` / 严格 `0.70`。MVP 直接保存 float，
> 未来 UI 可提供三档选择。

> **关于 `COPILOT_MIN_MESSAGES` 默认取 3 而非 5**：原需求文档建议 5，
> 但该文档自己的验收 Demo 批次只含 3~4 条有效消息，用 5 会让验收 Demo
> 直接返回空洞察。因此默认取 3，在保留「不为极小批次浪费 LLM 调用」意图的同时让 Demo 可用；
> 生产环境可按需调高。

# 日志

**Room Analysis**（不含密钥，也不记录完整弹幕内容）：

```
room_id, session_id, batch_size, cleaned_batch_size, analysis_duration_ms,
hot_question_count, hot_topic_count, alert_count, llm_used, error
```

**User Risk**：

```
room_id, session_id, user_id, message_count, rule_trigger,
risk_type, risk_probability, requires_review, llm_used, error
```

> 行为证据（`evidence`）只在 API 响应里提供给管理员，**不会**打进日志。

# 一条弹幕的完整旅程

1. `POST /api/v1/events` → Pydantic 校验为 `LiveEvent`（`app/api/events.py`）。
2. `EventDispatcher.dispatch`（`app/events/dispatcher.py`）分发：一条主链路 + 两条旁路。
   - **主链路**：`ReplyService.handle` 跑回复图，得到 `ReplyResult`（即 HTTP 响应）；
   - **旁路 A（群体）**：`CopilotService.ingest_event` 把弹幕写入 Room Buffer；
   - **旁路 B（个体）**：`ModerationService.ingest_event` 把弹幕写入该用户的行为 Buffer。
3. 旁路 A 未达窗口条件（30 秒 / 100 条）→ 结束；达到 → 跑 `RoomCopilotGraph`：
   `load_batch`（Token 控制）→ `preprocess_messages`（Cheap Filter）→ `analyze_batch`
   （一次 LLM / 启发式）→ `build_host_insight`，缓存最新 `HostInsight` 并清空窗口。
4. 旁路 B 每次写入后先做**规则预筛**（纯 Python）：未命中可疑规则 → 立即结束（零 Token 消耗）；
   命中 → 跑 `UserRiskGraph`：`load_user_window` → `calculate_behavior_features`
   → `analyze_user_risk`（一次 LLM / 启发式）→ `threshold_check` → `create_review`。
5. 风险概率 ≥ `MODERATION_AI_THRESHOLD` → 创建 `PENDING` 审核任务，等管理员判断（不处罚）。
6. 主播读 `GET /api/v1/copilot/{room}/{session}`；管理员读
   `GET /api/v1/moderation/reviews/{room}/{session}`，并提交
   `POST /api/v1/moderation/reviews/{review_id}/decision`。
7. 任一环节失败都只记录日志，`ReplyResult` 照常返回。

## Future Roadmap

- **Phase 3（建议优先）** — Moderation Human-in-the-loop：`interrupt()` → 管理员确认
  → `Command(resume=...)` → `mute_user` Tool → Java IM / Moderation Service
- 方向 B — Java Tool Integration：LiveAgent → Java API → Room / Gift / User / Statistics
- 方向 C — Room Memory + Trend Analysis：跨窗口热门问题 / 情绪 / 告警趋势
- 方向 D — Host Dashboard：FastAPI → WebSocket → 主播实时 Copilot 面板

## 为后续阶段预留的扩展点

| 扩展点 | 位置 | 说明 |
| --- | --- | --- |
| Redis Room Buffer | `app/buffer/room_buffer.py` | 新增 `MessageBuffer` 子类，Graph 与服务层不动 |
| Redis User Buffer | `app/buffer/user_buffer.py` | 新增 `UserBehaviorBuffer` 子类，同上 |
| 审核仓库落库 | `app/moderation/repository.py` | 新增 `ModerationReviewRepository` 子类接 PostgreSQL |
| 更换 Risk 分析器 | `app/moderation/analyzer.py` | 实现 `UserRiskAnalyzer` 协议即可换引擎 |
| 阈值三档模式 | `app/moderation/service.py` | 已是 float，UI 传 0.95 / 0.85 / 0.70 即可 |
| 真正执行禁言 | `app/moderation/nodes.py` | Phase 3 接 `interrupt()` + `mute_user` Tool（Java IM） |
| 更换 Room 分析器 | `app/analysis/analyzer.py` | 实现 `BatchAnalyzer` 协议 |
| 拆分分析节点 | `app/copilot/graph.py` | `analyze_batch` 可拆成 question / topic / alert 三节点再 aggregate |
| Room Memory | `app/copilot/service.py` | 目前只缓存「最新洞察」，可扩展为跨窗口趋势存储 |
| Java Tool Calling | `app/copilot/nodes.py` | 新增 Tool 节点，经 HTTP 调 Java Agent API（禁止直连 MySQL） |
| WebSocket 推送 | `app/api/` | 新增推送层，复用 `CopilotService.get_latest` 与 `ModerationService.list_reviews` |
