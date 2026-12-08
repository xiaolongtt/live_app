# yu-like 点赞（thumb）实现 —— 代码考古笔记

> 范围：`expand/yu-like`（后端 thumb-backend）+ `expand/yu-like/thumb-front`（Vue3 前端）。
> 依据：当前工作区源码（HEAD `cb6e099 Update README.md`，工作区仅对 `ThumbServiceRedisImpl` 加了 2 行注释）+ 该仓库 12 个教学期 git 提交；未编译、未启动，均为静态阅读结论。
> 约定：路径均相对 `E:\work_learn\java\live_app`；`文件:行号` 指当前工作区文件。README 宣称的 TiDB / Nginx / Docker / Grafana 属于部署层，仓库内代码只体现 Spring Boot + MySQL 驱动 + Redis + Pulsar。

---

## 0. 速览：一条真实生效的链路

```
POST /api/thumb/do {blogId}
        │
        ▼
ThumbController.doThumb                (Micrometer 计数 + 统一 BaseResponse)
        │  @Resource ThumbService thumbService —— 按字段名命中 bean "thumbService"
        ▼
ThumbServiceMQImpl.doThumb             ★ 当前唯一生效实现
        │
        ├─ 1. Session 里取 loginUser
        ├─ 2. 执行 Lua THUMB_SCRIPT_MQ（Redis Hash: thumb:{userId}）
        │       HEXISTS？→ -1 已点赞 / 否则 HSET blogId=1 → 1
        │       （判断+写入原子完成，这就是"防重复点赞"的核心）
        ├─ 3. 组装 ThumbEvent{userId, blogId, INCR, eventTime}
        ├─ 4. pulsarTemplate.sendAsync("thumb-topic", event)   ← 异步，不等落库
        │       失败回调里删除 Redis 标记作为回滚
        └─ 5. 直接 return true（HTTP 已经返回）
        │
        ▼
ThumbConsumer.processBatch (batch=true, @Transactional, subscription=thumb-subscription)
        ├─ 按 (userId, blogId) 分组，组内按 eventTime 升序
        ├─ 偶数条 → 整组视为净变化 0，丢弃；奇数条 → 取最后一条
        ├─ INCR → 收集 Thumb 行 + countMap[blogId] += 1
        ├─ DECR → 收集删除条件 + countMap[blogId] -= 1
        └─ 一个事务内：批量 delete、batchUpdateThumbCount(CASE WHEN)、saveBatch(500/批)
        │
        ▼
MySQL: thumb 表（唯一索引 userId+blogId）+ blog.thumbCount 冗余计数
```

**当前真实状态**（容易看错的地方）：

| 环节 | 现状 | 证据 |
| --- | --- | --- |
| 生效的 Service 实现 | `ThumbServiceMQImpl`（bean 名 `thumbService`，被 Controller 按名注入） | `ThumbServiceMQImpl.java:27`、`ThumbController.java:20-21` |
| `ThumbServiceRedisImpl`（Redis+Lua+时间片） | 保留为 bean `thumbServiceRedis`，**未生效** | `ThumbServiceRedisImpl.java:27` |
| `ThumbServiceImpl`（DB 事务 + 本地缓存版） | 保留为 bean `thumbServiceLocalCache`，**未生效** | `ThumbServiceImpl.java:24` |
| `SyncThumb2DBJob`（10s 增量落库） | `@Component` 被注释，**未启用**，是第三期方案 | `SyncThumb2DBJob.java:27` |
| `SyncThumb2DBCompensatoryJob`（凌晨补偿） | `@Component` 被注释，**未启用** | `SyncThumb2DBCompensatoryJob.java:24` |
| `ThumbReconcileJob`（对账补发） | **启用**（cron 每天 2:00） | `ThumbReconcileJob.java:27,41` |
| HeavyKeeper + Caffeine 本地热点缓存 | 代码在、也建了 Bean，但只被"未生效"的 `ThumbServiceImpl` 使用，**最终链路没接** | `CacheManager.java`、`ThumbServiceImpl.java:117` |

结论一句话：**最终方案 = Redis(Hash+Lua) 做原子去重与状态存储 → Pulsar 异步事件解耦 → 消费者批量聚合落库 → 唯一索引与对账任务兜底**；DB 版与 Redis 定时刷库版是前四期的历史实现，通过 bean 名并存保留。

---

## 1. 数据模型

建表脚本：`expand/yu-like/sql/create_table.sql`

```sql
create table blog (
    id bigint auto_increment primary key,
    userId bigint not null,
    title varchar(512), coverImg varchar(1024), content text not null,
    thumbCount int default 0 not null comment '点赞数',
    createTime datetime default CURRENT_TIMESTAMP not null,
    updateTime datetime default CURRENT_TIMESTAMP not null on update CURRENT_TIMESTAMP
);
create index idx_userId on blog (userId);

create table thumb (
    id bigint auto_increment primary key,
    userId bigint not null,
    blogId bigint not null,
    createTime datetime default CURRENT_TIMESTAMP not null
);
create unique index idx_userId_blogId on thumb (userId, blogId);
```

设计要点：

1. **`thumb` 是「谁赞了哪篇」的事实表**，`(userId, blogId)` 唯一索引是**幂等的最后一道防线**——即使消息重复、并发穿透，最多插入失败，不会出现两条同样的点赞记录。
2. **`blog.thumbCount` 是冗余计数**。点赞数属于典型"读多写少、可容忍短暂不一致"的统计量，冗余在内容表上避免每次列表页 `count(*)`。代价是要维护它与 `thumb` 行的一致性（这也是后面补偿/对账存在的原因）。
3. 实体用 MyBatis-Plus `@TableId(type = IdType.ASSIGN_ID)`（雪花 ID），`application.yml` 里 `map-underscore-to-camel-case: false`，因为表字段本身是驼峰（`thumbCount`、`userId`）。

---

## 2. 接口、鉴权与返回结构

### 2.1 接口清单

| 方法 | URL（实际是 `server.servlet.path=/api` 前缀） | 入参 | 出参 |
| --- | --- | --- | --- |
| POST | `/api/thumb/do` | JSON `{"blogId": 123}` → `DoThumbRequest` | `BaseResponse<Boolean>` |
| POST | `/api/thumb/undo` | 同上 | `BaseResponse<Boolean>` |
| GET | `/api/blog/list` | 无 | `BaseResponse<List<BlogVO>>` |
| GET | `/api/blog/get?blogId=123` | query | `BaseResponse<BlogVO>` |
| GET | `/api/user/login?userId=123` | query | 登录：把 User 写入 Session |
| GET | `/api/user/get/login` | Cookie(Session) | `BaseResponse<User>` |

`ThumbController.java:35-56` 只有 `do`/`undo` 两个写接口；`BlogVO` 在 `Blog` 字段之外多了 `hasThumb`（`BlogVO.java:46`）。**没有独立的"我是否点赞"接口**，`hasThumb` 随列表/详情一起返回。

### 2.2 统一返回与异常

- `BaseResponse{code,data,message}`，成功 `code=0`（`ResultUtils.java:14-16`）。
- 业务失败（"用户已点赞"、"用户未点赞"、未登录 NPE）在 Service 里 `throw RuntimeException`，被 `GlobalExceptionHandler` 兜成 **HTTP 200 + `code=50001` + message**（`GlobalExceptionHandler.java:22-26`）。所以前端 axios 不会进 reject，得自己判断 `code`。
- `JsonConfig` 把 `Long` 序列化成字符串（`JsonConfig.java:22-30`），避免 JS `Number` 精度丢失；前端 axios 也把所有 id 强转字符串（`request.js:10-18`）。

### 2.3 鉴权

没有拦截器/注解鉴权，`UserServiceImpl.getLoginUser` 直接读 Session 属性（`UserServiceImpl.java:19-21`）：

```java
return (User) request.getSession().getAttribute(UserConstant.LOGIN_USER);
```

Session 由 `spring-session-data-redis` 存 Redis（所以 `UserController.login` 里 `request.getSession().setAttribute(...)` 就能跨实例）。未登录时 `getLoginUser` 返回 null，`doThumb` 里 `loginUser.getId()` 直接 NPE → 50001。前端用 `userStore.isLoggedIn` 把按钮禁用规避。

`CorsConfig` 允许 `allowedOriginPatterns("*") + allowCredentials(true)`，给前后端分离调试用（`CorsConfig.java:16-26`）。

---

## 3. 演进史：四套实现、三次切换

git 历史就是这个项目的教学分期（`git -C expand/yu-like log --oneline`）：

| 期数 | 提交 | 做了什么 | 当时生效的 bean |
| --- | --- | --- | --- |
| 一期 1.1~1.3 | `445082c`/`89e0586`/`b5695f9` | 工程初始化、MyBatisX 生成 CRUD、DB 事务版点赞 | `ThumbServiceImpl` |
| 二期 2.1 | `37fa69b` | "用户是否点赞"从 DB 挪到 Redis Hash | `ThumbServiceImpl`（开始双写 Redis） |
| 三期 3.1 | `cdfc0bd` | 写路径整体搬 Redis + Lua + 临时计数 + 定时刷库 | `ThumbServiceRedisImpl`（`@Service("thumbService")`） |
| 四期 4.1 | `0326a9c` | 超级热点优化：Caffeine 本地缓存 + HeavyKeeper | `ThumbServiceImpl`（`@Service("thumbService")`，Redis 版改名 `thumbServiceRedis`） |
| 五期 5.1 | `2aa66f6` | 消息队列聚合消费；定时刷库任务停用；新增对账任务 | `ThumbServiceMQImpl`（`@Service("thumbService")`） |
| 六期 6.1 | `f4db15a` | Prometheus/Grafana 埋点 | 同上 |
| 七~九期 | `1bf28e0`/`3bc11a8`/`c85ee64` | 前端联调、JMeter 压测、前端代码 | 同上 |

bean 名切换可以直接用 `git show` 验证：

```
0326a9c:  ThumbServiceImpl  @Service("thumbServiceDB") → @Service("thumbService")
          ThumbServiceRedisImpl @Service("thumbService")  → @Service("thumbServiceRedis")
2aa66f6:  ThumbServiceImpl  @Service("thumbService")     → @Service("thumbServiceLocalCache")
          ThumbServiceMQImpl 新增 @Service("thumbService")
```

因为 `ThumbController` 用 `@Resource private ThumbService thumbService;`（按字段名注入），所以**谁叫 `thumbService` 谁生效**，另外两套只是"可切换的备选实现"。这既是教学演示，也是一种实用的灰度/降级手法（改一行注解即可回退到 Redis 版或 DB 版）。

三次切换解决的核心矛盾：

1. **DB 版**：强一致、实现简单，但每次点赞 = 2 条 SQL（更新 blog + 插 thumb）且要防并发，QPS 上限就是 DB 写入能力。
2. **Redis 版**：写请求全进 Redis，DB 只承接定时批量写，吞吐上去了，但"点赞数"要等定时任务，且停机可能丢 Redis 里的临时计数（所以有补偿任务）。
3. **MQ 版**：只把"去重标记"留在 Redis，真正的落库工作交给消息队列的消费者批量做；接口耗时 ≈ 1 次 Redis + 1 次异步 send，写放大被削峰、消费端还能做聚合去重，是最"企业级"的形态。缺点是多了一跳异步链路，必须补对账/死信。

---

## 4. 当前生效写链路（MQ 版）逐段拆解

### 4.1 Controller：只做转发 + 指标

```java
// ThumbController.java:26-49
public ThumbController(MeterRegistry registry) {
    this.successCounter = Counter.builder("thumb.success.count")...register(registry);
    this.failureCounter = Counter.builder("thumb.failure.count")...register(registry);
}
@PostMapping("/do")
public BaseResponse<Boolean> doThumb(@RequestBody DoThumbRequest req, HttpServletRequest request) {
    Boolean success;
    try {
        success = thumbService.doThumb(req, request);
        if (success) successCounter.increment(); else failureCounter.increment();
    } catch (Exception e) { failureCounter.increment(); throw e; }
    return ResultUtils.success(success);
}
```

注意 `undo` 没有指标埋点（`ThumbController.java:52-56`），是这套"可观测性"里的缺失项。

### 4.2 doThumb：Lua 去重 + 发事件

```java
// ThumbServiceMQImpl.java:40-71
public Boolean doThumb(DoThumbRequest req, HttpServletRequest request) {
    if (req == null || req.getBlogId() == null) throw new RuntimeException("参数错误");
    User loginUser = userService.getLoginUser(request);          // ① Session
    Long loginUserId = loginUser.getId();
    Long blogId = req.getBlogId();
    String userThumbKey = RedisKeyUtil.getUserThumbKey(loginUserId); // "thumb:{userId}"

    long result = redisTemplate.execute(                          // ② Lua 原子去重
            RedisLuaScriptConstant.THUMB_SCRIPT_MQ,
            List.of(userThumbKey), blogId);
    if (LuaStatusEnum.FAIL.getValue() == result) throw new RuntimeException("用户已点赞");

    ThumbEvent event = ThumbEvent.builder()                       // ③ 发事件
            .blogId(blogId).userId(loginUserId)
            .type(ThumbEvent.EventType.INCR)
            .eventTime(LocalDateTime.now()).build();
    pulsarTemplate.sendAsync("thumb-topic", event).exceptionally(ex -> {
        redisTemplate.opsForHash().delete(userThumbKey, blogId.toString(), true); // ④ 回滚标记
        log.error("点赞事件发送失败: userId={}, blogId={}", loginUserId, blogId, ex);
        return null;
    });
    return true;                                                   // ⑤ 立即成功
}
```

逐点说明：

- **② 是"防重复点赞"的全部**：`HEXISTS` 判断与 `HSET` 写入在同一个 Lua 脚本里执行，Redis 单线程串行执行脚本，不存在两个请求同时判断为"未点赞"再双双写入的窗口。不需要分布式锁。
- **③ sendAsync 不阻塞**，所以接口 RT 与消费者、DB 完全解耦；broker 抖动时接口仍快。
- **④ 是"尽力而为"的回滚**：发送失败回调里把 Redis 标记删掉，用户回到"未点赞"状态，可以重试。但注意这是**异步回调**，此时接口早已 `return true`——前端已经显示"点赞成功"。这是链路里天然的一个不一致窗口（见 §14）。
- **⑤ 为什么可以直接返回 true**：业务上"点赞成功"的语义被降级为"已被系统受理"，真正的持久化由消费端保证（最终一致）。这是 MQ 方案的典型取舍。
- `delete(userThumbKey, blogId.toString(), true)` 的第三个参数 `true` 其实是**第二个 hash field**（`Object... hashKeys`），不是 `delete(key, field)` 的布尔开关。它会顺手删掉一个名为 `"true"` 的字段（存在与否都无害），但同时暴露了作者对 API 的误用（见 §14）。

### 4.3 undoThumb：镜像操作

```java
// ThumbServiceMQImpl.java:74-104
long result = redisTemplate.execute(
        RedisLuaScriptConstant.UNTHUMB_SCRIPT_MQ, List.of(userThumbKey), blogId);
if (result == LuaStatusEnum.FAIL.getValue()) throw new RuntimeException("用户未点赞");
ThumbEvent event = ... EventType.DECR ...;
pulsarTemplate.sendAsync("thumb-topic", event).exceptionally(ex -> {
    redisTemplate.opsForHash().put(userThumbKey, blogId.toString(), true); // 回滚：恢复标记
    ...
});
return true;
```

取消点赞同样"先改状态、再发事件"；发送失败时把标记塞回 Redis（值为 Boolean `true`，与 Lua 写的 `1` 类型不同，但因为读路径只用 `HEXISTS`，暂时无碍）。

### 4.4 事件模型

```java
// ThumbEvent.java:14-24
private Long userId;
private Long blogId;
private EventType type;      // INCR / DECR
private LocalDateTime eventTime;
```

`eventTime` 是消费端做"同一 (user,blog) 多事件排序取最后状态"的依据，所以必须在生产端打时间戳。

---

## 5. Redis 数据结构与 Lua 脚本

### 5.1 Key 设计

| Key | 类型 | Field → Value | 谁写 | 用途 |
| --- | --- | --- | --- | --- |
| `thumb:{userId}` | Hash | `blogId` → `1`（生效链路）/ `thumbId`（DB 版）/ `0`（本地缓存的负缓存） | `THUMB_SCRIPT_MQ`、`ThumbServiceImpl` | 用户维度点赞集合，O(1) 判断"是否已点赞"；列表页一次 `multiGet` 批量取 |
| `thumb:temp:{HH:mm:SS}` | Hash | `userId:blogId` → `±1` | 只有未生效的 `ThumbServiceRedisImpl` 写 | 三期方案的"临时计数缓冲"，10 秒一个时间片，供定时任务聚合落库 |

`RedisKeyUtil.java:10-19`、`ThumbConstant.java:11-18`。为什么用 Hash 而不是 Set：Hash 的 field 是 `blogId`，value 还能带 `thumbId` 等元数据；按用户聚合在一个 key 里，列表页可以用一次 `HMGET`/`multiGet` 取回整页的点赞状态。如果做成 `thumb:{userId}:{blogId}` 的 String key，key 数量会爆炸且无法批量取。

### 5.2 生效中的 Lua（MQ 版）

```lua
-- THUMB_SCRIPT_MQ
local userThumbKey = KEYS[1]
local blogId = ARGV[1]
if redis.call("HEXISTS", userThumbKey, blogId) == 1 then
    return -1            -- 已点赞
end
redis.call("HSET", userThumbKey, blogId, 1)
return 1                 -- 成功
```

取消点赞就是把 `HEXISTS==1` 反过来判断、然后 `HDEL`（`RedisLuaScriptConstant.java:86-120`）。返回码用 `LuaStatusEnum` 映射：`-1` 失败、`1` 成功。

要点：

1. **原子性**：客户端两次命令（先查后写）存在竞态；Lua 把"判断 + 写入"合成一次服务端执行，天然互斥。
2. **减少 RTT**：一次 `EVAL` 代替两次命令往返，高并发下这点很值钱。
3. **幂等语义**：重复点赞返回 -1，Service 转成"用户已点赞"异常，不会产生第二条事件。
4. **脚本要短**：Redis 执行 Lua 期间会阻塞其他命令，脚本里别放循环/复杂逻辑。这里的脚本只有 3 条命令，安全。

### 5.3 三期方案的 Lua（未生效，但值得理解）

`THUMB_SCRIPT` 除了维护 `thumb:{userId}`，还要累加 `thumb:temp:{timeSlice}` 里的 `userId:blogId` 计数（`RedisLuaScriptConstant.java:21-44`）：

```lua
-- 1. 已点赞？
if redis.call('HEXISTS', userThumbKey, blogId) == 1 then return -1 end
-- 2. 取临时计数，+1
local oldNumber = tonumber(redis.call('HGET', tempThumbKey, hashKey) or 0)
redis.call('HSET', tempThumbKey, hashKey, oldNumber + 1)
-- 3. 标记用户已点赞
redis.call('HSET', userThumbKey, blogId, 1)
```

时间片算法（`ThumbServiceRedisImpl.java:96-100`）：

```java
String timeSlice = DateUtil.format(now, "HH:mm:") + (DateUtil.second(now) / 10) * 10;
// 11:20:23 → "11:20:20"，每 10 秒一个桶
```

这不是"为了好看"，而是三个目的：**分桶避免单个 Hash 无限膨胀**、**定时任务可以按片消费后整 key 删除**、**数据可重放**（片数据保留到任务处理完）。三期的 `SyncThumb2DBJob` 每 10 秒扫上一片、聚合后写库，写的就是这个 key。

### 5.4 序列化的坑

`RedisConfig` 给 `RedisTemplate` 配了 `StringRedisSerializer`（key/hashKey）+ `Jackson2JsonRedisSerializer` 且 `activateDefaultTyping(..., NON_FINAL)`（value/hashValue）（`RedisConfig.java:25-34`）。注意 `Long/Integer/Boolean/String` 都是 **final 类型**，`NON_FINAL` 不会给它们加类型信息，所以它们在 Redis 里就是普通 JSON 标量（`1`、`true`、`"abc"`）；只有非 final 的 POJO 才会带 `["类名", {...}]` 形式。真正的坑在**读回来时目标类型是 `Object`**：Jackson 把 JSON 数字反序列化成 `Integer`，而 DB 版实现里 `ThumbServiceImpl.java:121` 直接 `(Long) thumbIdObj`，就会 `ClassCastException`——不管这个值是 Lua 写的还是 Java 写的。当前生效链路只用 `HEXISTS`/`HDEL`，不读 value，所以不受影响；混用/切换实现时要特别注意这个"数据格式不兼容"。

### 5.5 全景速查：Redis Key / 数据类型 / 命令 / TTL

**一句话结论：业务侧只有 Hash 这一种数据类型；计数（thumbCount）不在 Redis，留在 MySQL；登录态由 Spring Session 自动维护，用到 Hash / String / Set 三种结构。** 全模块没有 List、ZSet、Bitmap、HyperLogLog、Stream、普通 String 业务 key，也没有 `SET NX` 分布式锁。

#### A. 业务 key（`thumb:` 前缀）

| Key 模板 | 数据类型 | field | value | 谁写 | 谁读 | TTL | 是否生效 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `thumb:{userId}` | **Hash** | `blogId`（字符串） | `1`（Lua 裸值，生效链路）/ `thumbId`（DB 版，`opsForHash().put` 写的 JSON 数字，读回是 `Integer`）/ `true`（MQ 发送失败回滚）/ `0`（DB 版的负缓存） | `RedisLuaScriptConstant.THUMB_SCRIPT_MQ`、`UNTHUMB_SCRIPT_MQ`（Lua `HSET/HDEL`）；`ThumbServiceImpl`（`opsForHash().put/delete`） | `hasThumb` 用 `HEXISTS`；列表页用 `multiGet`（HMGET）；对账任务用 `HKEYS` | **无**（永不过期） | ✅ |
| `thumb:temp:{HH:mm:SS}` | **Hash** | `userId:blogId` | `±1`（点赞 +1 / 取消 -1） | 三期 Lua `THUMB_SCRIPT` / `UNTHUMB_SCRIPT` | `SyncThumb2DBJob` 用 `entries`（HGETALL）；补偿任务用 `keys` 找残留；刷完 `DEL` | **无**（靠任务删除） | ❌ 仅历史实现 |

`RedisKeyUtil.java:10-19` 生成 key；`ThumbConstant.java:11-18` 定义前缀。时间片 `HH:mm:SS` 由 `ThumbServiceRedisImpl.java:96-100` 计算（每 10 秒一个桶，如 `11:20:23 → 11:20:20`）。

#### B. 登录态 key（Spring Session 自动创建，不是业务代码写的）

点赞接口从 `request.getSession().getAttribute(LOGIN_USER)` 取用户（`UserServiceImpl.java:19-21`），Session 由 `spring-session-data-redis` 落在 Redis 里，Boot 默认 `indexed` 模式：

| Key 模板 | 数据类型 | 说明 | TTL |
| --- | --- | --- | --- |
| `spring:session:sessions:{sessionId}` | **Hash** | 字段 `creationTime` / `lastAccessedTime` / `maxInactiveInterval` / `sessionAttr:LOGIN_USER`（User 对象，经 `GenericJackson2JsonRedisSerializer` 序列化） | 默认 30 分钟（滑动续期） |
| `spring:session:sessions:expires:{sessionId}` | **String** | 过期标记 key，配合过期事件清理 | 30 分钟 + 余量 |
| `spring:session:expirations:{分钟桶}` | **Set** | 该分钟到期的 sessionId 集合，供定时清理 | 框架维护 |
| `spring:session:index:*` | Set | 只有启用 Spring Security/principal 索引才会出现，本项目没有 | — |

`RedisConfig.java:40-44` 专门把 `springSessionDefaultRedisSerializer` 换成 `GenericJackson2JsonRedisSerializer`，所以 Session 里的 User 是 JSON（带 `@class` 类型信息），不是 JDK 序列化。

#### C. 实际执行过的 Redis 命令（数据面）

| 命令 | 出处 | 作用 |
| --- | --- | --- |
| `HEXISTS` / `HSET` / `HDEL` | 四个 Lua 脚本 | 判断是否点赞、标记、取消 |
| `HGET` / `HSET` | 三期 Lua | 读临时计数并 ±1 |
| `HMGET` | `BlogServiceImpl.getBlogVOList` → `opsForHash().multiGet` | 列表页一次取回整页点赞状态 |
| `HGETALL` | `SyncThumb2DBJob` → `opsForHash().entries` | 一次读整个时间片 |
| `HKEYS` | `ThumbReconcileJob` → `opsForHash().keys` | 对账时取某用户 Redis 里的 blogId 集合 |
| `EVAL/EVALSHA` | `redisTemplate.execute(DefaultRedisScript, keys, args)` | 执行 Lua（Spring Data Redis 会先 EVALSHA，失败回退 EVAL） |
| `DEL` | `SyncThumb2DBJob` 刷完删时间片；`HDEL` 由 Lua 调 | 清理临时 key |
| `KEYS` | `SyncThumb2DBCompensatoryJob`（未启用） | `thumb:temp:*` 全量匹配，**阻塞命令** |
| `SCAN` | `ThumbReconcileJob` → `redisTemplate.scan(ScanOptions...)` | 游标遍历 `thumb:*`，比 KEYS 安全 |
| Session 相关 | `HMSET/HGETALL/EXPIRE/SADD` 等 | Spring Session 内部使用 |

#### D. 没用到哪些类型，以及为什么

| 类型 | 如果换它 | 没用它的原因 |
| --- | --- | --- |
| String `thumb:{userId}:{blogId}` | `SET/EXISTS/DEL` | 一个用户点赞 N 篇就有 N 个 key，**key 数量爆炸**，列表页无法一次批量取 |
| Set `thumb:{userId}` | `SISMEMBER/SADD/SREM` | 只存 member，**存不下 thumbId**；二期 DB 版取消点赞需要 `removeById(thumbId)`，所以用 Hash 的 value 存 thumbId。但注意：**对当前生效的 MQ 链路，Set 其实也够用**（只判断成员是否存在），保留 Hash 主要是历史兼容 |
| ZSet | `ZADD` 带 score | 没有"按点赞时间排序/排行榜"需求；点赞数统计在 DB，不在 Redis |
| List | `LPUSH` | 没有消息队列/收件箱场景（消息队列用的是 Pulsar） |
| Bitmap | `SETBIT` | 理论上可以按 blog 维度做 `blogId → 用户位图` 省内存，但要按用户维度查"我赞过哪些"，位图不适合；也没做亿级 UV 统计 |
| String 计数器 `thumb:count:{blogId}` | `INCR` | 计数权威在 MySQL 的 `blog.thumbCount`（`UPDATE ... + CASE WHEN`），Redis 只承担"状态"和"去重" |
| HyperLogLog / Stream | — | 无 UV 统计 / 无事件流需求 |

#### E. 选 Hash 的四个理由（面试可直接背）

1. **一个用户一个 key**：`thumb:{userId}` 天然按用户聚合，key 数量 = 有点赞行为的用户数，而不是"用户 × 博客"。
2. **O(1) 判断**：`HEXISTS thumb:{userId} {blogId}`，亿级用户下也是常数时间。
3. **批量读友好**：列表页一次 `HMGET`（`multiGet`）取回整页 blogId 的点赞状态，不用 N 次往返。
4. **field 可带元数据**：value 从 `1` 演进到 `thumbId`，同一结构能支撑"取消点赞时删哪一行"的老方案。

#### F. 容量 / 大 key / 热 key / 集群注意事项

- **无 TTL**：`thumb:{userId}` 永不过期。用户取关/删博客不会清理；Redis 一旦被 flush，点赞状态全丢（无"从 DB 重建"任务）。
- **大 key**：单个用户如果赞了 10 万篇，这个 Hash 会有 10 万个 field，`HGETALL/HKEYS` 会阻塞；正常读路径只用 `HEXISTS/HSET`，不受影响，但对账任务的 `HKEYS` 有风险。
- **热 key**：`thumb:{userId}` 是按用户分的，正常情况下不热；但压测/大 V 场景下同一 userId 被高频请求，这个 key 会成为单分片热点——四期的 HeavyKeeper + Caffeine 本地缓存就是为它准备的，可惜最终生效的 MQ 链路没接。
- **集群限制**：三期 Lua 一次操作**两个 key**（`thumb:temp:{slice}` + `thumb:{userId}`），在 Redis Cluster 下两个 key 不同 slot 会直接 `CROSSSLOT` 报错；要上集群必须给 key 加 hash tag（如 `thumb:{userId}:temp` 之类）或改成单 key 脚本。**生效的 MQ 版脚本只有 1 个 key，反而是集群安全的设计**——这是一个很适合主动提的点。
- **内存估算**：假设 100 万活跃用户、人均 50 个赞，约 100 万 key / 5000 万 field，按每 field 几十字节估算就是 GB 级；再乘上"亿级流量"的用户量，Redis 需要分片/集群，且要给 `thumb:*` 规划独立实例/DB。

### 5.6 Hash 结构是怎么设计的（key/field/value/编码/边界）

#### 5.6.1 全模块的 Hash 清单

| # | Hash key | 角色 | field | value | 生命周期 |
| --- | --- | --- | --- | --- | --- |
| 1 | `thumb:{userId}` | **用户点赞状态集合**（生效链路的核心） | `blogId` | `1`（存在性标记；历史实现为 `thumbId`/`0`/`true`） | 永久 |
| 2 | `thumb:temp:{HH:mm:SS}` | **10 秒增量计数缓冲**（三期方案） | `userId:blogId` | `±1`（实际只会是 `-1/0/1`） | 刷库后 `DEL` |
| 3 | `spring:session:sessions:{sessionId}` | **登录 Session**（Spring Session 自动维护） | `creationTime`/`lastAccessedTime`/`maxInactiveInterval`/`sessionAttr:LOGIN_USER` | 时间戳 / 数字 / User JSON | 默认 30 分钟滑动 TTL |

除这三个外，全模块没有别的 Hash；`thumb:temp:*` 的清理、对账用的 `SCAN`/`KEYS` 都只是 key 遍历，不是新结构。

#### 5.6.2 `thumb:{userId}`：以"用户"为分片维度

```
key   = "thumb:" + userId              // 一个用户一个 Hash
field = blogId                          // 点赞了哪篇
value = 1                               // 只表示"存在"；不存计数、不存时间
```

设计决策逐条拆：

| 决策 | 做法 | 理由 / 代价 |
| --- | --- | --- |
| **key 按 userId 分** | `thumb:{userId}` | 点赞状态天然是"某人赞过哪些"，按用户聚合后，`hasThumb` 只需 1 次 `HEXISTS`；列表页一次 `HMGET` 取整页。代价：单个用户点赞很多时变成大 key |
| **field 用 blogId** | `blogId.toString()` | key 已含用户维度，field 只剩博客维度；`HSET`/`HEXISTS` 都是 O(1)。field 是字符串（Long 的十进制表示），所以 `hasThumb` 入参也要 `blogId.toString()` |
| **value 用常量 1** | Lua `HSET ... 1` | 生效链路只需要"存在/不存在"，value 不参与逻辑，用 `1` 最省空间；`HEXISTS` 不读 value，连反序列化都省了 |
| **不存点赞时间/计数** | 时间在 `thumb.createTime`（MySQL），计数在 `blog.thumbCount` | Hash 只做"状态位图"的角色，不背业务字段；Redis 内存最省 |
| **无 TTL** | 不设置过期 | 点赞状态不能被"过期"；代价是用户注销/删博客不会自动清理，Redis 内存只增不减 |
| **无 hash tag** | key 里没有 `{...}` | 单 key 操作不需要；但如果要上 Redis Cluster 且 Lua 同时操作两个 key，就需要 hash tag（见 5.6.6） |

> **为什么不是 Set？** 生效的 MQ 链路其实只需要 membership，`Set` 也能做（`SISMEMBER/SADD/SREM`）。用 Hash 是历史原因：二期要存 `thumbId` 以便取消点赞时 `removeById(thumbId)`；后来方案换成了"取消时按 userId+blogId 删行"，但 key 结构沿用了。**这是可以指出来的设计冗余**：纯 MQ 链路下 Hash 的 value 完全没被读。

#### 5.6.3 `thumb:temp:{HH:mm:SS}`：以"时间片"为分片维度

```
key   = "thumb:temp:" + 时间片（每 10 秒一个，如 11:20:20）
field = userId + ":" + blogId
value = 点赞 +1 / 取消 -1（同一 field 反复操作会在 -1/0/1 间变化）
```

设计要点：

- **时间分桶**：每 10 秒一个 key，既避免"全局一个 Hash 无限膨胀"，也让定时任务可以"消费完整个 key 再删"。
- **field 复合键**：Redis Hash 的 field 是一个字符串，没有"两列"概念，所以用 `:` 把 `userId` 和 `blogId` 拼起来；落库任务 `split(":")` 还原。因为两者都是数字，不会歧义；`:` 与 key 里的分隔符相同也不冲突（split 只作用于 field 值）。
- **value 的取值语义**：Lua 每次点赞 `+1`、取消 `-1`。由于同一用户对同一博客在 Redis 里已被 `HEXISTS` 去重（不能连续点赞两次），所以同一 field 的取值只可能是 `-1 / 0 / 1`：
  - `1` → 新增一条点赞；
  - `-1` → 删除一条点赞（用户在本片之前就赞过，本片内取消）；
  - `0` → 本片内点赞又取消，净变化 0，落库任务直接跳过（`ThumbTypeEnum.NON`，`SyncThumb2DBJob.java:84-88`）；
  - 其他值 → 打 `数据异常` 日志（说明状态被外部改坏了）。
- **清理由任务负责**：刷库成功后在虚拟线程里 `DEL`；没有 TTL 兜底，所以才有"凌晨补偿任务扫残留 key"。
- **只被历史实现使用**：生效的 MQ 链路不写这个 key，因此线上不存在（除非从三期版本升级残留）。

#### 5.6.4 `spring:session:sessions:{sessionId}`：框架的 Hash

Spring Session 把一个 Session 存成一个 Hash：元信息 + `sessionAttr:` 前缀的属性字段。登录时 `request.getSession().setAttribute(LOGIN_USER, user)` 最终就是 `HSET spring:session:sessions:{id} sessionAttr:LOGIN_USER <User JSON>`，并给整个 Hash 设 TTL（默认 30 分钟，访问一次续期）。它和点赞业务没有直接关系，但**点赞接口取用户靠它**，所以列进来。

#### 5.6.5 Hash 的底层编码与内存（面试常问）

Redis 对 Hash 有两种编码，自动切换：

| 编码 | 触发条件（Redis 7 默认） | 特点 |
| --- | --- | --- |
| `listpack`（旧版本 `ziplist`） | field 数 ≤ `hash-max-listpack-entries`（默认 128）**且** 每个 field/value 长度 ≤ `hash-max-listpack-value`（默认 64 字节） | 连续内存、无指针，小 Hash 非常省内存 |
| `hashtable` | 超过以上任一阈值 | 哈希表 + SDS，单 field 内存约几十字节，O(1) 但比 listpack 费内存 |

对应到本项目：

- `thumb:{userId}`：点赞 <128 篇的用户停在 `listpack`（极省内存）；重度用户（>128 篇）自动转 `hashtable` 并不可逆（除非重新写入小 Hash）。可以用 `OBJECT ENCODING thumb:123` / `MEMORY USAGE thumb:123` 现场验证。
- `thumb:temp:{slice}`：10 秒片内一旦超过 128 个事件就转 `hashtable`，属于预期行为。
- 想懒一点判断大 key：`redis-cli --bigkeys`（按类型抽样）或 `redis-cli --hotkeys`（需要 LFU 淘汰策略）。

内存粗估：listpack 编码下每 field 约十几~几十字节；hashtable 编码下每 field（key SDS + value + dict entry）约 60~100 字节。所以"100 万用户 × 人均 50 赞"约 5000 万 field，量级在 GB 级，亿级流量必须上集群/分片。

#### 5.6.6 设计边界与可改进点

1. **Hash 不是"无界容器"**：`thumb:{userId}` 没有 field 上限，重度用户可能是几 MB 的大 key；`HGETALL/HKEYS` 会阻塞（对账任务 `ThumbReconcileJob` 用了 `HKEYS`，热点用户上有风险）。正常读路径 `HEXISTS/HSET` 不受影响，但应改成 **`HSCAN`** 分批遍历。
2. **无 TTL + 无重建**：删博客/注销用户不会清理；Redis 丢数据后没有"从 MySQL `thumb` 表重建 Hash"的任务。改进：加一个按需重建/定期修复 Job（类似对账，但方向反过来）。
3. **value 语义混用**：同一个 key 里可能同时存在 Lua 写的 `"1"`、Java 写的 `thumbId`（JSON 数字）、`true`、`0`。建议为每套实现用不同 key 前缀（如 `thumb:v2:{userId}`），或干脆只保留一种实现。
4. **生效链路其实可以不写 Lua**：单 key 的"不存在才写"用 **`HSETNX`** 一条命令就是原子的（返回 0/1）；取消用 **`HDEL`** 返回删除个数即可判断"未点赞"。三期之所以必须 Lua，是因为要同时原子操作 `thumb:temp:*` 和 `thumb:{userId}` 两个 key。**可以主动指出：MQ 版的 Lua 是继承了旧方案的写法，不是必需。**
5. **集群下双 key 脚本会挂**：`thumb:temp:{slice}` 与 `thumb:{userId}` 在 Redis Cluster 大概率不同 slot，`EVAL` 会报 `CROSSSLOT`。要么加 hash tag 按用户分片（`thumb:{123}` 与 `thumb:temp:{123}:slice`），要么像 MQ 版一样只操作单 key。
6. **热点 key**：极端情况下同一个 `thumb:{userId}` 被高频读，会压到单个 Redis 节点；四期的 HeavyKeeper + Caffeine 本地缓存就是针对它的，但最终链路没接。真正上量可以考虑"本地缓存 + 热点探测"或按 userId 再做二级分片（`thumb:{uid%N}:{uid}`）。

---

## 6. 消费端：批量聚合与落库

### 6.1 Listener 声明

```java
// ThumbConsumer.java:39-54
@PulsarListener(
        subscriptionName = "thumb-subscription",
        topics = "thumb-topic",
        schemaType = SchemaType.JSON,
        batch = true,
        subscriptionType = SubscriptionType.Shared,
        // consumerCustomizer = "thumbConsumerConfig",   ← 被注释
        negativeAckRedeliveryBackoff = "negativeAckRedeliveryBackoff",
        ackTimeoutRedeliveryBackoff = "ackTimeoutRedeliveryBackoff",
        deadLetterPolicy = "deadLetterPolicy")
@Transactional(rollbackFor = Exception.class)
public void processBatch(List<Message<ThumbEvent>> messages) { ... }
```

- `Shared` 订阅：多实例竞争消费，天然水平扩展（同一条消息只给一个实例）。
- `batch = true`：一次回调拿到一批消息。
- 两个 backoff 和 DLQ 策略都**按 bean 名**引用了 `ThumbConsumerConfig` 里定义的 Bean。
- `@Transactional`：整批落库要么全成、要么全回滚；抛异常 → 容器 nack → 按 `negativeAckRedeliveryBackoff`（1s→60s，×2）重投；重投超过 3 次 → 进 `thumb-dlq-topic`。
- DLQ 消费端（`ThumbConsumer.java:30-36`）只打日志 + "已通知相关人员"，没有自动修复。

### 6.2 聚合算法：奇偶抵消 + 取最后状态

```java
// ThumbConsumer.java:77-110（简化）
Map<Pair<Long,Long>, ThumbEvent> latestEvents = events.stream()
    .collect(Collectors.groupingBy(
        e -> Pair.of(e.getUserId(), e.getBlogId()),
        Collectors.collectingAndThen(Collectors.toList(), list -> {
            list.sort(Comparator.comparing(ThumbEvent::getEventTime));
            if (list.size() % 2 == 0) return null;   // 偶数组：点赞/取消成对，净变化 0
            return list.get(list.size() - 1);        // 奇数组：取最后一个动作
        })));
latestEvents.forEach((pair, event) -> {
    if (event == null) return;
    if (event.getType() == INCR) { countMap.merge(blogId, 1L, Long::sum); thumbs.add(...); }
    else { wrapper.or().eq(userId).eq(blogId); countMap.merge(blogId, -1L, Long::sum); }
});
```

这段是整个项目最"有设计感"的地方，本质是**在批内做状态归并**：

- 同一用户对同一博客，在一个批次里产生 `INCR, DECR`（手抖/连点）→ 偶数条，净效果为 0，整组丢弃，DB 一次写都不用做。
- `INCR, DECR, INCR` → 3 条（奇数），最后一个动作是 INCR → 只需插入一行、计数 +1。
- 因为 Lua 已经保证同一时刻 Redis 里只有"已赞/未赞"两态，正常情况下不会出现 `INCR, INCR`；但如果出现（比如重投），偶数/奇数规则依然能收敛到"与当前状态一致"的结果，减少重复写。

### 6.3 批量写库

```java
// ThumbConsumer.java:112-131
if (needRemove.get()) thumbService.remove(wrapper);       // 一条 SQL 删多个 (user,blog)
batchUpdateBlogs(countMap);                               // 一条 SQL 更新多篇 blog 的计数
batchInsertThumbs(thumbs);                                // saveBatch(thumbs, 500)
```

计数更新 SQL（`BlogMapper.xml:20-31`）：

```sql
UPDATE blog
SET thumbCount = thumbCount + CASE id
    WHEN #{key} THEN #{value}      <!-- value 是 +1/-1，支持负数 -->
    ...
END
WHERE id IN (...)
```

一条 SQL 完成"多篇博客各自加减不同值"，避免 for 循环 N 条 update；`thumbCount = thumbCount + ...` 是数据库层面的原子增量，不怕并发更新覆盖。`saveBatch` 分批 500 是为了控制单条 SQL 的包体大小。

### 6.4 批接收策略实际可能没生效（重要）

`ThumbConsumerConfig` 声明了 `BatchReceivePolicy(maxNumMessages=1000, timeout=10s)`、NACK/ACK 超时 backoff、DLQ 策略（`ThumbConsumerConfig.java:20-66`）。但：

- backoff/DLQ 是通过 `@PulsarListener` 的属性按 bean 名引用的，**生效**。
- 批接收策略是通过实现 `PulsarListenerConsumerBuilderCustomizer#customize` 设置的，而 `@PulsarListener` 里的 `consumerCustomizer = "thumbConsumerConfig"` **被注释掉了**。
- Spring for Apache Pulsar 1.2.3 的自动应用逻辑（`PulsarListenerAnnotationBeanPostProcessor#postProcessEndpointsBeforeRegistration`）是：**只有全项目恰好 1 个 `@PulsarListener` 端点时**，才会把容器里唯一的 `PulsarListenerConsumerBuilderCustomizer` 自动挂上去（源码里有日志 "Setting the only registered PulsarListenerConsumerBuilderCustomizer on the only registered @PulsarListener"）。
- 本项目有 **3 个** `@PulsarListener`（`processBatch`、`consumerDlq`，以及常被忽略的 demo `PulsarBootHelloWorld.listen`）→ 该分支被跳过 → **1000 条/10s 的批接收策略大概率没生效**，实际走 Pulsar 客户端默认 `BatchReceivePolicy`（约 10 条 / 10MB / 100ms）。
- 后果：批量聚合的收益变小（每批只有 10 条左右），但吞吐不会崩，只是"聚合消费"的教学点没完全落地。这个点很适合面试时主动提（"我发现注解里 customizer 被注释了，看了 Spring Pulsar 源码确认只有单 listener 才会自动装配"）。

---

## 7. 读链路：`hasThumb` 与列表批量

### 7.1 详情

```java
// BlogServiceImpl.java:50-60
BlogVO blogVO = new BlogVO();
BeanUtil.copyProperties(blog, blogVO);
if (loginUser != null) {
    blogVO.setHasThumb(thumbService.hasThumb(blog.getId(), loginUser.getId()));
}
```

生效实现里 `hasThumb` 就是一次 Redis `HEXISTS`（`ThumbServiceMQImpl.java:107-109`），不查 DB。

### 7.2 列表：一次 multiGet 解决 N+1

```java
// BlogServiceImpl.java:63-85
List<Object> thumbList = redisTemplate.opsForHash()
        .multiGet(RedisKeyUtil.getUserThumbKey(loginUser.getId()), blogIdList);
for (int i = 0; i < thumbList.size(); i++) {
    if (thumbList.get(i) != null) blogIdHasThumbMap.put(Long.valueOf(blogIdList.get(i)...), true);
}
```

整页博客只发一次 Redis 命令，把"当前用户是否赞过这些 blog"一次性取回；没登录则跳过（`hasThumb` 直接返回 null）。`thumbCount` 仍从 DB 读（`blog` 表字段），所以"我点赞后立刻刷新列表"时，`hasThumb` 一定是最新的，但 `thumbCount` 可能还没被消费者 +1（最终一致，通常毫秒~百毫秒级）。

---

## 8. 定时任务三件套

三个 Job 构成"主通道 + 兜底 + 修复"的闭环，但**只有对账任务是启用的**（因为主通道换成了 MQ）。

### 8.1 `SyncThumb2DBJob`：10 秒增量落库（未启用）

`SyncThumb2DBJob.java:40-48`：

```java
@Scheduled(fixedRate = 10000)
@Transactional(rollbackFor = Exception.class)
public void run() {
    DateTime now = DateUtil.date();
    String date = DateUtil.format(now, "HH:mm:") + (DateUtil.second(now) / 10 - 1) * 10;
    syncThumb2DBByDate(date);   // 处理"上一片"
}
```

`syncThumb2DBByDate`（`:50-108`）：`HGETALL thumb:temp:{date}` → 遍历 `userId:blogId → ±1` → `+1` 收集 `Thumb` 待插、`-1` 收集删除条件并 `wrapper.or()` 拼接、按 blogId 汇总增量 → `saveBatch` + `remove` + `batchUpdateThumbCount` → 虚拟线程里删掉这个时间片 key。

设计意图：把 10 秒内所有点赞/取消聚合成一批 SQL，DB 压力从"每次点赞 2 条 SQL"降到"每 10 秒若干条批量 SQL"。

已知缺陷（都很适合面试被追问）：

- **秒 < 10 时时间片算出 `HH:mm:-10`**（`:45`），这次执行空跑；更关键的是最后一个时间片 `:50` 永远不会被常规任务处理（下一次执行算成 `HH:mm:-10`），只能等凌晨补偿。
- **`Thread.startVirtualThread` 删 key 发生在事务提交之前**（`:105-107`）：如果事务随后回滚，Redis 数据已被删，永久丢；反过来任务本身是 `@Transactional`，`syncThumb2DBByDate` 是同类自调用，仍在事务内。
- 多实例同时跑会重复累加计数（无分布式锁/无幂等判断）；`HGETALL` 一次读全量（代码里留了"数据量过大分批"的 TODO）。
- `thumbCount` 可能被减成负数（没有下限保护）。

### 8.2 `SyncThumb2DBCompensatoryJob`：凌晨补偿（未启用）

`SyncThumb2DBCompensatoryJob.java:34-49`：`cron "0 0 2 * * *"` 扫 `thumb:temp:*` 全部残留 key，逐个调 `syncThumb2DBByDate`。解决"服务在两次任务之间挂掉，Redis 里还有没落库的时间片"的问题。缺陷：`KEYS` 阻塞扫描、无事务、无锁、重复执行会重复加赞、异常中断后续。

### 8.3 `ThumbReconcileJob`：对账补发（启用）

`ThumbReconcileJob.java:41-75`：

```java
@Scheduled(cron = "0 0 2 * * ?")
public void run() {
    // 1. SCAN "thumb:*" 收集所有 userId
    // 2. 对每个 userId：Redis hash keys vs MySQL thumb 行
    Set<Long> diff = Sets.difference(redisBlogIds, mysqlBlogIds);  // Redis 有、DB 无
    // 3. 对差集重新发 INCR 事件，交给消费者补写
}
```

它解决的是 MQ 版最怕的"消息在 Redis 标记成功后丢失"：以 **Redis 的点赞状态为准**，把 DB 缺失的补回来。注意是单向的（只补 INCR，不处理"DB 有 Redis 无"），也**不修 `blog.thumbCount`**。

缺陷：

- `SCAN match("thumb:*")` 会匹配到 `thumb:temp:*`（如果三期数据残留），`Long.valueOf("temp:...")` 抛 `NumberFormatException` 直接中断任务。
- 逐用户查 DB（N 次 SQL），全量拉取的 `thumb` 行可能很大；代码注释写着"该分片下"但并没有分片参数，多实例会重复跑。
- 补发失败只打日志；对差集逐条 `sendAsync`，没有批量/限流。

### 8.4 三者关系

| 任务 | 数据源 | 作用 | 启用 |
| --- | --- | --- | --- |
| SyncThumb2DBJob | `thumb:temp:*` | 10s 级主通道（三期方案） | 否 |
| SyncThumb2DBCompensatoryJob | `thumb:temp:*` | 停机兜底（三期方案） | 否 |
| ThumbReconcileJob | `thumb:{userId}` + `thumb` 表 | MQ 链路对账补发 | 是 |

---

## 9. 本地热点缓存（四期方案，最终未接入生效链路）

### 9.1 CacheManager：本地缓存 + 热点探测

```java
// CacheManager.java:30-45
@Bean
public TopK getHotKeyDetector() {
    hotKeyDetector = new HeavyKeeper(100, 100000, 5, 0.92, 10);
}
@Bean
public Cache<String, Object> localCache() {
    return Caffeine.newBuilder().maximumSize(1000).expireAfterWrite(5, TimeUnit.MINUTES).build();
}
```

读流程（`CacheManager.java:60-88`）：

1. 拼复合 key `hashKey + ":" + key`（如 `thumb:123:456`），先查 Caffeine；
2. 命中 → 返回 + `hotKeyDetector.add(key, 1)`；
3. 未命中 → `HGET` 回源 Redis → 计数；
4. 只有 `addResult.isHotKey()` 为 true（进入 Top100）才写入本地缓存。

`putIfPresent`（`:90-97`）只在本地已有该 key 时更新——保证本地缓存"只装热点"，冷 key 不会因为一次写就把 1000 个槽位占满。

写侧配合：`ThumbServiceImpl.doThumb/undoThumb` 在写 Redis 后调 `cacheManager.putIfPresent(...)`，让本机缓存立即看到新值（`ThumbServiceImpl.java:73,108`）。

### 9.2 HeavyKeeper 在算什么

`HeavyKeeper` 是"TopK 热点 key 探测"的近似算法（d-left Count-Min 变体）：

- `depth=5` 行 × `width=100000` 列的桶数组，每个桶存 `{fingerprint, count}`；
- `add(key, inc)`：对每行取 `hash(key)%width` 的桶——空桶占位；指纹相同则累加；指纹不同则以 `decay^count` 的概率把原计数减 1（`decay=0.92`，查表预计算），减到 0 就被新 key 抢占；
- 取 5 行中的最大计数 `maxCount`，≥ `minCount=10` 才进大小为 `k=100` 的小顶堆（TopK）；
- 每 20 秒 `fading()`：所有桶计数/堆计数/total 右移一位（除以 2），实现**滑动窗口衰减**——这样"曾经热但现在不热"的 key 会自然掉出 TopK。

这是对 Caffeine 的"准入策略"：不是所有 key 都值得进本地缓存，只有真正的高频 key 才进，防止本地缓存被长尾 key 污染（本地缓存小、无淘汰策略优势时尤其重要）。

### 9.3 为什么最终没生效 + 实现缺陷

- 只有 `ThumbServiceImpl`（bean `thumbServiceLocalCache`）用了 `CacheManager`；生效的 `ThumbServiceMQImpl.hasThumb` 直接查 Redis。所以这套优化在最终链路里是"挂着的备选"。
- `HeavyKeeper.java:56` 的桶下标 `int bucketNumber = Math.abs(hash(keyBytes)) % width;` 在 `for (int i = 0; i < depth; i++)` 里**每行都用同一个 hash**，没有加行种子 → 5 行退化成同一行，冲突率比设计值高很多（正确的 d-left/Count-Min 实现会对每行加不同哈希种子）。
- 热点统计的 key 是 `blogId`（`hotKeyDetector.add(key=blogId)`），但本地缓存是 `userId:blogId` 维度，两套维度不一致，热点判定和缓存对象对不上。
- 本地缓存无 singleflight/逻辑过期，5 分钟到期瞬间可能有并发回源；多实例之间没有失效广播，跨节点最多脏 5 分钟。对"点赞状态"这种弱一致场景可接受，但如果同一用户切节点，可能看到"已点赞"却点不了（Lua 会返回已点赞）。
- 堆里的 key 经过 `fading` 计数减半后不会主动淘汰（只在新 key 到来时比较），TopK 集合会偏"历史热"。

---

## 10. 前端点赞交互（thumb-front）

### 10.1 组件与状态

`ThumbButton.vue` 接收 `blogId / count / hasThumb` 三个 props，按钮的选中态**只看 props.hasThumb**，数字**只看 props.count**（`:30-43`、`:78-86`）。真正的状态源是后端 `BlogVO.hasThumb`，不是 Pinia 里的 `thumbedBlogs`（那个 Set 实际是死代码，见 §14）。

点击流程（`ThumbButton.vue:52-75`）：

```js
const debouncedThumbAction = debounce(async (blogId, currentStatus) => {
  if (currentStatus) await thumbStore.undoThumb(blogId);
  else                await thumbStore.doThumb(blogId);
}, 200);

const handleClick = () => {
  if (!userStore.isLoggedIn) return;          // 未登录：静默 return
  debouncedThumbAction(props.blogId, props.hasThumb);
};
```

- **200ms 防抖**（`utils/index.js:31-44`），连点只发最后一次；
- 传入的是点击瞬间的 `hasThumb` 快照，所以"点快了导致状态漂移"的概率被防抖压掉一部分；
- **没有乐观更新**：界面等接口返回 `code===0 && data===true` 后才改状态（`thumb.js:38-47`）。

### 10.2 成功后如何同步 UI

`thumb store` 更新 `thumbedBlogs` 后调 `blogStore.updateBlogThumbStatus(blogId, true/false)`（`thumb.js:43-44`）：

```js
// blog.js:114-135
if (this.blogDetails[stringId]) { blog.hasThumb = hasThumb; blog.thumbCount += hasThumb ? 1 : -1; }
const blogIndex = this.blogs.findIndex(...);
if (blogIndex !== -1) { ... 同样更新列表项 ... }
```

列表页和详情页共用同一个 `blogStore`（`blogs[]` + `blogDetails{}`），所以两处点赞状态一致；组件收到新 props 后自动变色，计数用 `<transition>` + `:key` 做翻牌动画（`ThumbButton.vue:16-20`）。

### 10.3 登录态与请求

- `userStore.restoreLogin()`：从 localStorage 取 `userId`，再调 `GET /user/login?userId=...` 重建 Session（`user.js:71-77`）；所以刷新页面后点赞状态能恢复（依赖后端 Session Redis）。
- axios：`baseURL:'/api'`、`withCredentials:true`、超时 10s；响应拦截器**不解包** `BaseResponse`，只处理 HTTP 401 跳登录（`request.js:41-64`）。业务失败（`code=50001`）由 store 判断。
- `vite.config.js` 只有 vue 插件、**没有 dev proxy**，说明开发时要么同源部署、要么靠网关/Nginx 反代（README 里确实用了 Nginx）。

---

## 11. 可观测性与压测

- `ThumbController` 注册 `thumb.success.count` / `thumb.failure.count` 两个 Counter，失败（含异常）都计入 failure（`ThumbController.java:26-33`）。`undo` 没埋点。
- `application.yml:35-45` 暴露 `health,prometheus`，并配置了 HTTP 耗时百分位（P50/75/90/95/99），配合 Prometheus + Grafana 看 RT 与 QPS。HTTP 层面的指标由 Spring Boot Actuator 自动提供。
- `ThumbBackendApplicationTests` 里有两个"工具型"测试：批量造 5 万用户（`:44-51`）、用 MockMvc 依次登录 5 万用户并把 `userId,sessionId` 导出到 `session_output.csv`（`:56-88`）。后者是给 JMeter 压测用的：**预登录拿到 session 再压点赞接口**，避免登录本身成为瓶颈。`application.yml` 里没有 `spring.threads.virtual.enabled`，Java 21 虚拟线程只在 `SyncThumb2DBJob` 里被显式用到一次（`Thread.startVirtualThread`），README 说的"虚拟线程"在生效链路里没体现。

---

## 12. 三套实现对比（选型视角）

| 维度 | DB 事务版 `ThumbServiceImpl` | Redis+Lua+定时刷库 `ThumbServiceRedisImpl` | MQ 聚合消费 `ThumbServiceMQImpl`（生效） |
| --- | --- | --- | --- |
| 写路径 | `synchronized(userId.intern())` + 编程式事务；更新 blog 计数 + 插 thumb | Lua 写 Redis 临时计数 + 用户标记 | Lua 只写用户标记 + 发 Pulsar 事件 |
| hasThumb | 本地缓存（Caffeine+HeavyKeeper）→ Redis | Redis HEXISTS | Redis HEXISTS |
| 落库时机 | 同步 | 每 10s 定时批量 | 消费端批量（毫秒级） |
| 一致性 | 强（DB 事务） | 最终（延迟 10s 量级） | 最终（毫秒~秒级） |
| 吞吐 | 受 DB 写能力限制 | 高（写全在 Redis） | 最高（削峰 + 聚合 + 批量 SQL） |
| 主要风险 | 单机锁、DB 压力 | 定时任务丢片/重复、时间片边界 bug | 消息丢失/重复、计数漂移、需对账与 DLQ |
| 适用 | 小流量、强一致要求 | 中高流量、能接受秒级延迟 | 高并发大流量、可接受最终一致 |

> 注意：DB 版里的 `synchronized(loginUser.getId().toString().intern())` 只能保证**单机**互斥；多实例部署时真正的兜底是 `thumb` 表唯一索引（插入冲突回滚）。`intern()` 锁字符串常量池也是一个反模式（常量池会被撑大、且不同 JVM 不共享），生产不建议。

---

## 13. 一致性 / 幂等矩阵

| 场景 | 保护手段 | 是否覆盖 | 漏洞 |
| --- | --- | --- | --- |
| 并发重复点赞 | Lua `HEXISTS+HSET` 原子 | ✅ | 无（这是最可靠的一环） |
| 绕过 Redis 直接打 DB/切实现 | `thumb` 唯一索引 `(userId,blogId)` | ✅ | 插入冲突会让整批事务回滚并重试，最终可能进 DLQ |
| 消息丢失（send 失败） | `sendAsync(...).exceptionally` 删 Redis 标记 | ⚠️ 部分 | 回调异步，接口已返回成功；用户需刷新才能看到真实状态 |
| 消息丢失（broker/消费者异常） | 重试 backoff + DLQ + 每日对账补发 | ⚠️ 部分 | DLQ 只打日志；对账只补"Redis 有 DB 无"，不修计数 |
| 消息重复投递 | 批次内奇偶归并 + 唯一索引 | ⚠️ 部分 | DECR 没有唯一约束保护，重复消费可能重复减 `thumbCount` |
| Redis 数据丢失/被 flush | 无 | ❌ | `hasThumb` 直接变 false，用户可再次点赞，唯一索引挡住重复行但计数会多加；无"从 DB 重建 Redis"任务 |
| `thumbCount` 漂移 | 无 | ❌ | 对账任务不校验计数；没有定时全量重算 |
| 停机导致 Redis 临时数据未落库 | 凌晨补偿任务（已停用） | ❌（当前链路） | 三期方案才有；MQ 链路不写 temp key |
| 未登录/非法 blogId | 无 | ❌ | NPE→50001；不校验 blog 是否存在，可产生孤儿 thumb 行 |

一句话：**"不重复"做得最扎实（Lua + 唯一索引），"不丢"靠对账兜底，"计数准确"最薄弱**。

---

## 14. 薄弱处 / 经不起追问的地方（均可指到行）

1. **接口先返回成功、回滚在异步回调里**：`ThumbServiceMQImpl.java:64-70`，`sendAsync` 失败时前端已经看到"点赞成功"。
2. **`delete(userThumbKey, blogId.toString(), true)` 参数误用**：`:65`，第三个参数是第二个 hash field，不是开关；会顺手删一个叫 `"true"` 的字段。
3. **回滚时写入的值类型不一致**：`:98` 写入 Boolean `true`，与 Lua 的 `1` 不同；若切回 DB 版实现，`(Long)` 强转会炸。
4. **批接收策略可能没生效**：`ThumbConsumerConfig` 的 1000 条/10s 策略需要被挂到 listener 上，但注解里的 `consumerCustomizer` 被注释（`ThumbConsumer.java:45`），而 spring-pulsar 1.2.3 只在**单 listener** 时自动装配；项目实际有 3 个 `@PulsarListener`（batch、DLQ、demo）→ 实际按默认 ~10 条/100ms 收批。
5. **DECR 重复消费会导致计数漂移**：`ThumbConsumer.java:105-109` 每次 DECR 都 `-1`，删除本身是幂等的（删不到不报错），计数不是。
6. **`thumbCount` 无下限**：`ThumbConsumer` + `BlogMapper.xml:20-31`，多减会变负数。
7. **对账任务扫 `thumb:*` 会命中 `thumb:temp:*`**：`ThumbReconcileJob.java:47-53`，`Long.valueOf("temp:...")` 抛异常中断；且逐用户查 DB、无分片、只补单向。
8. **定时刷库任务的时间片边界 bug**：`SyncThumb2DBJob.java:45`，秒<10 时算出 `HH:mm:-10`；`:50` 片在常规任务里永远处理不到。
9. **虚拟线程删 key 可能早于事务提交**：`SyncThumb2DBJob.java:105-107`，事务回滚就丢数据。
10. **Redis 是点赞状态的唯一真相源且无 TTL/无重建**：`thumb:{userId}` 永远不过期；Redis 一旦丢数据，只能靠用户重新点赞/DB 反推，没有 warm-up 任务。
11. **本地缓存若启用：多实例最多脏 5 分钟**、热点维度与缓存维度不一致、HeavyKeeper 的 depth 退化（`HeavyKeeper.java:56` 每行同 hash）。
12. **前端 `isLoading` 是全局互斥锁**：`thumb.js:31/64`，点赞 A 的同时点 B 会被静默丢弃；按钮没有 loading 态、失败没有提示（只 `console.error`）。
13. **前端计数补丁不校验原状态**：`blog.js:121-134` 无条件 `±1`，多标签页/重复回调会越加越多；`thumbedBlogs` / `setThumbStatus` 基本是死代码。
14. **未登录/非存在 blogId 无校验**：`ThumbServiceMQImpl.java:44-46`、`BlogServiceImpl.java:54-57`。
15. **无降级方案**：README 讲"DB/缓存/MQ 三级降级"，仓库里没有任何 fallback/熔断/开关代码（全仓 grep `fallback|degrad|sentinel|circuit` 为空）。Redis 或 Pulsar 挂掉，点赞直接不可用。

---

## 15. 面试深挖点（按被问概率排序）

1. **怎么防重复点赞？** Lua 里 `HEXISTS + HSET` 原子执行；不用分布式锁的原因是单 key 的"判读+写入"用脚本就能原子；DB 唯一索引是最后防线。
2. **为什么点赞状态是 Hash 不是 Set/String？** Hash field=blogId 可 O(1) 判断、value 可带 thumbId；按用户聚在一个 key 里，列表页一次 `multiGet`；String key 会 key 爆炸，Set 无法存元数据/批量取。
3. **为什么用 MQ？** 把"点赞数落库"这种非核心、可延迟的写从请求链路剥离：接口只做一次 Redis + 一次异步 send，RT 稳定；消费端批量聚合 + 批量 SQL，把 DB 的写放大压到最低；代价是最终一致 + 需要补偿/对账/DLQ。
4. **消费端为什么按 (user,blog) 聚合、偶数丢弃？** 同批内点赞/取消可抵消，取最后状态即可，减少无效 DB 写；奇数/偶数规则还能把重复投递收敛掉。
5. **`thumbCount` 为什么冗余在 blog 表？怎么保证不丢？** 列表页要展示点赞数，`count(*)` 太贵；用 `UPDATE ... thumbCount = thumbCount + CASE ...` 原子增量；用补偿/对账兜底。追问：对账只修了 thumb 行没修计数——这是可以主动承认并给出"定时全量重算"改进的点。
6. **HeavyKeeper 和 Count-Min Sketch 的关系？** CMS 是"估算频次"，HeavyKeeper 在此之上用指纹 + 概率衰减淘汰 + TopK 堆，解决"热点 key 探测"；`fading` 做滑动窗口；Caffeine 只装 TopK，防止长尾污染。
7. **临时计数为什么要按 10 秒时间片？** 分桶避免大 key、方便定时任务整 key 消费后删除、数据可重放；缺点是边界效应和停机丢片，所以需要补偿任务。
8. **最终一致怎么保证？** 生产端 Redis 标记先行 + 事件；消费端批量事务 + 唯一索引；失败 NACK 重试、超限进 DLQ；每日对账把"Redis 有 DB 无"补发。缺口：计数漂移、Redis 丢数据无重建。
9. **压测怎么做的？** 预登录 5 万用户导出 `userId,sessionId` CSV，JMeter 直接带 session 压 `/api/thumb/do`，避免登录干扰；监控看 Prometheus 的 QPS/RT/成功失败计数。
10. **如果让你改造，第一步做什么？** 修 consumer 的批接收策略（去掉多余的 DLQ listener 或显式引用 customizer）、DECR 幂等（按 (user,blog) 当前 DB 状态判断再决定减不减）、补一个"从 thumb 表全量重算 thumbCount + 重建 Redis"的任务、给临时 key 加 TTL、加登录拦截器与降级开关。

---

## 16. 距离"企业级"还差什么（成熟度评估 + 改进路线图）

> 先定标准：企业级不等于"用了 Redis + MQ"，而是**可预期地正确（一致性/幂等）、可容错（降级/熔断）、可运维（可观测/调度/发布）、可演进（工程化/数据治理）、可度量（SLO/容量）**。按这五条看，这个项目的架构方向是对的，差距集中在"正确性细节、安全、可靠性、可观测性、工程化"五块。

### 16.1 成熟度总评

| 维度 | 当前水平 | 企业级要求 | 差距 |
| --- | --- | --- | --- |
| 一致性 / 幂等 | Redis 去重 + 唯一索引做到了"不重复"，但事件无幂等键、计数会漂移、对账单向 | 端到端幂等、可对账可修复、计数可重算 | **P0** |
| 安全 | Session + 任意 userId 登录接口，CORS 全放开，无限流 | 真实认证/授权、防刷、审计、限流 | **P0** |
| 可靠性 | 无熔断/降级/开关，MQ 发送无超时重试，任务无分布式锁，Redis 单点 | 多级降级、故障隔离、可恢复 | **P0** |
| 可观测性 | 2 个 Counter + actuator；无 traceId、无 MQ lag、无对账差异指标、无告警 | RED 指标 + Tracing + 告警 + SLO | P1 |
| 性能 / 扩展 | 接口 RT 好；但列表无分页、大 key/热 key、计数热点行、消费者单线程 | 容量规划、分片、热点治理、压测基线 | P1 |
| 工程化 / 交付 | 无 Docker/CI/Flyway、配置明文、仅 1 个测试类、三套实现靠 bean 名切换 | 可重复构建、可回滚、测试金字塔、配置治理 | P1 |
| 数据治理 | 无 TTL/归档/重建/清理，删除博客与注销用户无级联 | 数据生命周期、可重建、可审计 | P2 |
| 前端体验 | 无乐观更新、无错误提示、无 loading 态、死代码、console.log | 交互容错、可访问性、可维护 | P2 |

### 16.2 P0：正确性 —— 现在会"算错/丢数据"的地方

1. **事件没有幂等键（eventId）**：`ThumbEvent` 只有 `userId/blogId/type/eventTime`，消费端无法判断"这条消息我处理过没有"。重复投递时：INCR 靠唯一索引挡（但整批回滚→重投→最终 DLQ）；**DECR 没有任何保护**，重复消费会重复 `-1`，`thumbCount` 漂移。
   - 改进：事件加 `eventId`（Snowflake/UUID），消费端用"幂等表 `thumb_event(event_id unique)`"或 Redis `SETNX event:{id} EX 7d` 去重；或消费前查 `(user,blog)` 当前 DB 状态，按目标状态幂等写入（状态机：`INSERT ... ON DUPLICATE KEY` / `DELETE ... WHERE`，计数只在"实际变更行数>0"时加减）。
2. **`thumbCount` 没有对账**：`ThumbReconcileJob` 只补"Redis 有 DB 无"的 INCR，不校验计数、不处理"DB 有 Redis 无"，也不做全量重算。
   - 改进：新增 `ThumbCountReconcileJob`——按 blog 分页 `SELECT blogId, thumbCount` 与 `SELECT blogId, count(*) FROM thumb GROUP BY blogId` 对比，差异写修复表（先 dry-run 出报表、再自动修）；同时补"从 MySQL 重建 Redis Hash"的反向任务。
3. **发送与标记不原子**：`sendAsync` 的失败回滚发生在异步回调，接口已返回成功；broker 收到但消费前宕机则依赖对账。
   - 改进：发送改为"带超时的同步发送 + 失败立即回滚 Redis 并抛错"，或落**本地消息表（outbox）**由后台补发；至少加发送失败重试队列 + 失败计数告警。
4. **唯一索引冲突处理粗暴**：`saveBatch` 撞唯一索引 → 整批事务回滚 → 重投 → 3 次后进 DLQ。
   - 改进：`INSERT IGNORE` / `ON DUPLICATE KEY UPDATE`，冲突视为幂等成功；或先按 (user,blog) 批量查已存在的再过滤。
5. **Batch 聚合的奇偶规则是"启发式"而非严格幂等**：它能让"同批成对事件"抵消，但跨批的重复投递、丢消息组合仍可能偏离真实状态。
   - 改进：以"DB 当前状态"为基准做状态机写入，而不是以"事件次数"推断。
6. **生命周期缺失**：删除博客、注销用户、内容下架时，`thumb` 行、`thumb:{userId}` 里的 field、`blog.thumbCount` 都不会清理；点赞不校验 `blog` 是否存在（可产生孤儿行）。
7. **列表接口无分页/排序**：`BlogController.list()` 直接 `blogService.list()` 全表返回（`BlogController.java:32-37`），数据量上万就不可用；没有游标/缓存。
8. **`thumbCount` 可被减成负数**：没有下限保护，也没有"计数不能小于 0"的约束。

### 16.3 P0：安全 —— 最刺眼的一块

1. **登录接口可以任意登录**：`GET /user/login?userId=123` 直接把该用户塞进 Session（`UserController.java:25-30`），无密码/验证码/签名。教学项目无所谓，企业级是致命洞。
   - 改进：真实认证（短信/密码/OAuth2/JWT），或像 live_app 那样由**网关鉴权后透传可信 userId**，业务服务不再暴露登录接口。
2. **CORS 全放开 + 携带 Cookie**：`allowedOriginPatterns("*")` + `allowCredentials(true)`（`CorsConfig.java:22`），生产应白名单 + 网关统一处理。
3. **无 CSRF 防护**：Session + Cookie 模式，且存在 GET 有副作用的登录接口；企业级用 Spring Security 的 CSRF Token 或 SameSite=Strict + 自定义头校验。
4. **无限流/防刷**：点赞接口无"单用户每秒/每分钟"限制，脚本可把任意博客刷爆（每次请求都合法，Lua 只防重复不防频率）。
   - 改进：网关限流 + 业务层 Redis 滑动窗口/令牌桶（`INCR + EXPIRE`、Lua 固定窗口、或 Sentinel 热点参数限流），按 `userId/IP/接口` 维度；再加设备指纹/风控。
5. **无参数校验**：缺 `spring-boot-starter-validation`，`@Valid` 全无，非法 `blogId`/空 body 靠 NPE；错误码只有 `50001` 一刀切。
6. **可观测=可审计缺失**：谁在什么时间赞了哪篇，无审计日志/操作日志。
7. **knife4j 在生产开启**（`application.yml:28-31`），接口文档暴露。

### 16.4 P0/P1：可靠性 —— README 说的"三级降级"在代码里不存在

1. **无熔断/降级/开关**：Redis 挂 → `HEXISTS` 异常 → 点赞 500；Pulsar 挂 → `sendAsync` 失败 → 用户看到"成功"但数据丢；Session 在 Redis → 连登录都挂。
   - 改进：Resilience4j/Sentinel 包住 Redis/MQ 调用；定义降级策略：
     - Pulsar 不可用 → 降级为"直接写 DB（同步事务）"或写本地失败表后台补发；
     - Redis 不可用 → 点赞写降级 DB（唯一索引兜底）、读降级 DB；或直接拒绝并返回可重试错误码；
     - 用配置中心做**开关**（打开/关闭 MQ 异步、切换实现），配合灰度。
2. **MQ 生产端无超时/重试/本地兜底**：`sendAsync` 无超时参数、无重试；失败只回滚标记。
3. **定时任务无分布式调度**：`@Scheduled` 多实例部署时每个实例都会跑——对账任务会重复补发、补偿任务会重复加赞。
   - 改进：ShedLock / XXL-Job / ElasticJob；任务分片（按 userId 取模）+ 执行记录 + 失败重试 + dry-run。
4. **消费者配置与运维不足**：批接收 customizer 实际没挂上（§6.4）、`concurrency` 默认 1、无消费 lag 监控、DLQ 只打日志。
   - 改进：显式 `consumerCustomizer`、按分区并发消费、DLQ 自动重放/告警/死信管理页、消费 lag 指标。
5. **Redis 是单点**：没有主从/哨兵/集群、没有内存淘汰策略与容量规划；`thumb:{userId}` 无 TTL；Session 与业务共用 Redis。
   - 改进：Redis Cluster/主从 + 业务/ Session 分实例或分 DB + 大 key 治理 + 内存告警。
6. **无缓存防护**：本地缓存没有 singleflight/逻辑过期/空值占位；5 分钟过期瞬间并发回源；多实例不广播失效。
7. **连接池/线程池未调参**：Jedis pool 用默认值（max-active 默认 8），高并发下会成为瓶颈；虚拟线程未开启（`spring.threads.virtual.enabled` 缺失）。

### 16.5 P1：性能与扩展 —— 流量再涨 10 倍会先撞哪里

1. **热点行 `blog.thumbCount`**：批量聚合后依然是对"同一篇博客同一行"的 `UPDATE`，热门内容会形成行锁争抢。
   - 改进：计数分桶（`blog_count_{blogId}_{0..N}` 多行/多 key 累加，读时求和）+ 定时合并；或把计数放 Redis 分片 `INCR` 再由定时任务落库；TiDB 只能缓解不能消除热点。
2. **大 key / 热 key**：`thumb:{userId}` 重度用户几 MB；对账 `HKEYS` 全量阻塞；同一 userId 高频请求压单分片。
   - 改进：`HSCAN` 分批、按用户哈希分片（`thumb:{uid%N}:{uid}`）、修复 HeavyKeeper 后把本地缓存接回读链路、热点用户单独缓存。
3. **读链路无多级缓存**：blog 详情/列表直接查 DB（列表全表），没有 Caffeine + Redis 两级缓存、没有缓存预热/降级。
4. **消费者吞吐**：单线程 + 批策略失效 + 批量大小未调优，压测"聚合消费"的收益没有完全兑现。
5. **数据库**：无连接池参数、无慢 SQL 监控、无读写分离/分库分表（TiDB 只是部署层宣称）、无 Flyway 迁移管理。
6. **没有容量与压测基线**：JMeter 脚本产出的 `session_output.csv` 是手工流程，仓库里没有压测脚本/基线报告/混沌演练。

### 16.6 P1：可观测性 —— 现在"出问题只能靠猜"

1. **指标太少**：只有 `thumb.success.count` / `thumb.failure.count`（且 undo 没埋点）。缺：
   - 接口 RED（QPS/RT P99/错误率）；
   - Redis 命令 RT/错误率、连接池使用率；
   - Pulsar 生产成功率/失败数、消费 lag、DLQ 数量；
   - 业务指标：点赞去重命中数、批量聚合比、对账差异条数、`thumbCount` 漂移量、缓存命中率。
2. **无链路追踪**：一次点赞跨 HTTP→Redis→Pulsar→Consumer→MySQL→定时任务，出了不一致无法定位；建议 OpenTelemetry（Micrometer Tracing）注入 traceId，日志 MDC 打印，事件带 `eventId` 贯穿全链路。
3. **无告警**：DLQ 堆积、消费 lag 增长、对账差异 > 阈值、点赞失败率突增、Redis 内存/命中率异常都没有告警（README 提到 Alertmanager，仓库无配置）。
4. **无 SLO/值班/故障预案**：没有"点赞成功率 99.9%、P99 < 100ms"这类目标和错误预算。

### 16.7 P1：工程化与交付

1. **无容器化/CI/CD**：仓库没有 Dockerfile / docker-compose / Jenkinsfile / `.github`，README 宣称 Docker 部署但代码库无产物。
2. **无配置治理**：`application.yml` 里数据库/Redis 地址是 `xxx` 明文占位；只有 `local` profile；无配置中心（Nacos/Apollo）、无密钥管理（Vault/KMS）、无多环境隔离。
3. **无数据库迁移**：`sql/create_table.sql` 手工执行，无 Flyway/Liquibase，无版本化。
4. **测试太少**：只有 `ThumbBackendApplicationTests`（contextLoads、造 5 万用户、导 session CSV），没有单元/集成/并发测试。企业级至少要：
   - 单元测试：聚合奇偶逻辑、Lua 结果映射、计数 SQL；
   - 集成测试：Testcontainers 起 Redis/Pulsar/MySQL，测"重复消费、消息丢失、对账修复"；
   - 并发测试：同用户并发点赞不超赞、不同用户并发同一 blog 计数正确；
   - 压测脚本入库 + 基线报告。
5. **代码结构**：三套实现靠 bean 名切换（改注解才能切）→ 建议策略模式 + 配置开关 + `@ConditionalOnProperty`；删除注释掉的 dead code；topic/subscription 硬编码（`"thumb-topic"`）应外置配置；异常体系只有 `RuntimeException` + 50001，应分类错误码；`IService<Thumb>` 直接暴露 CRUD、Controller 依赖具体实现，建议按聚合边界收敛接口。
6. **无运维手册/故障预案**：DLQ 怎么处理、对账差异怎么修、Redis 扩容步骤、回滚方案，都没有文档。

### 16.8 P2：数据治理与前端

- **数据生命周期**：无归档/冷热分离/TTL；`thumb` 表只增不删；注销用户/删除博客无级联清理；无数据质量周报（计数 vs 行数）。
- **业务规则缺失**：不能点赞自己？点赞上限？取消再点频率？互动通知/消息？这些"产品级"规则都没有。
- **前端**：无 TypeScript、无错误提示/重试、无 loading 态、无乐观更新与回滚、死代码（`thumbedBlogs`）、生产 `console.log`、无 Vite proxy、无构建发布说明。

### 16.9 两周改造路线（按 ROI 排序）

| 优先级 | 动作 | 收益 |
| --- | --- | --- |
| 1 | 登录鉴权真实化（或网关透传 userId）+ 关闭任意登录接口 | 堵住最大安全洞 |
| 2 | 事件加 `eventId` + 消费幂等表；唯一键冲突改幂等插入 | 防重复消费/计数漂移 |
| 3 | 新增 `thumbCount` 全量重算 + 双向对账（先 dry-run） | 把"算错"变成"可修复" |
| 4 | 生产端同步发送带超时 + 失败立即回滚/本地失败表 | 缩小丢消息窗口 |
| 5 | 限流（用户/IP/接口）+ DLQ 告警 + 消费 lag 监控 | 防刷 + 可发现 |
| 6 | 修复 batch customizer、消费者并发、HSCAN、TTL/重建任务 | 吞吐 + 大 key 治理 |
| 7 | 分页 + 读链路两级缓存 + 计数分桶 | 支撑数据量增长 |
| 8 | Flyway + Dockerfile + CI + Testcontainers 集成测试 | 可交付、可回归 |
| 9 | OpenTelemetry + Grafana 看板 + Alertmanager 规则 | 可观测、可值班 |
| 10 | 全链路压测基线 + 混沌演练（杀 Redis/Pulsar） | 验证降级真实有效 |

### 16.10 面试怎么讲"教学版 vs 企业级"

标准答法分三层：

1. **肯定架构**：Redis(Lua) 原子去重 → MQ 解耦削峰 → 消费端批量聚合 → DB 唯一索引 + 对账兜底，这套骨架在高并发点赞场景是对的；
2. **指出关键缺口**（挑 5 个，每个都带方案）：事件无幂等键、`thumbCount` 对账缺失、无熔断降级、鉴权与限流缺失、可观测性不足；
3. **给出优先级和取舍**：先正确性（幂等/对账）再可靠性（降级/调度）最后工程化（CI/可观测），并说明"教学项目为了讲清楚原理保留了三套实现、注释掉的 Job 和简化的鉴权，这些在生产必须收敛"。

---

## 17. ThumbServiceMQImpl 全流程逐帧回放

> 这一节把「一次点赞/取消」从 HTTP 进来一直到 MySQL 落库、再到兜底对账的过程按时间顺序拉通，配合状态快照和故障矩阵，方便整体理解（细节仍见 §4/§6）。

### 17.1 组件与角色

| 组件 | 身份 | 在流程中的职责 |
| --- | --- | --- |
| `ThumbController` | HTTP 入口 | 参数透传、成功/失败计数器、`BaseResponse` 包装 |
| `UserServiceImpl` | 会话 | 从 Spring Session（Redis）取 `LOGIN_USER` |
| `ThumbServiceMQImpl`（bean `thumbService`） | 写业务 | 只做两件事：Redis 去重标记 + 发 Pulsar 事件；不碰 DB |
| `RedisLuaScriptConstant.THUMB_SCRIPT_MQ` | Redis 原子操作 | `HEXISTS → HSET/HDEL` 判断"是否已赞"并改状态 |
| `PulsarTemplate<ThumbEvent>` | MQ 生产者 | `sendAsync("thumb-topic", event)`，异步、不阻塞请求 |
| `thumb-topic` + `thumb-subscription`（Shared） | MQ | 存事件、多实例竞争消费 |
| `ThumbConsumer.processBatch` | 消费端 | 批内聚合归并 → 一个事务批量落库 → 成功才 ack |
| `BlogMapper.batchUpdateThumbCount` | DB | `UPDATE blog SET thumbCount = thumbCount + CASE ...` |
| `ThumbReconcileJob` | 兜底 | 每天 2:00 以 Redis 为准补发缺失的 INCR 事件 |

### 17.2 一次点赞（U 赞 B）的时序

```
浏览器            ThumbController      Redis            Pulsar           ThumbConsumer         MySQL
  │  POST /api/thumb/do {blogId:B}        │                │                  │                  │
  │──────────────────▶│                  │                │                  │                  │
  │                   │ Session 取 U      │                │                  │                  │
  │                   │ HEXISTS thumb:U B │                │                  │                  │
  │                   │─────────────────▶│                │                  │                  │
  │                   │ 0（未赞）         │                │                  │                  │
  │                   │◀─────────────────│                │                  │                  │
  │                   │ HSET thumb:U B 1  │                │                  │                  │
  │                   │（Lua 内原子完成） │                │                  │                  │
  │                   │─────────────────▶│                │                  │                  │
  │                   │ sendAsync(event)  │                │                  │                  │
  │                   │──────────────────────────────────▶│                  │                  │
  │  {code:0,data:true}                  │                │ 投递给订阅者      │                  │
  │◀──────────────────│                  │                │─────────────────▶│                  │
  │                   │                  │                │                  │ ① 批内聚合        │
  │                   │                  │                │                  │ ② 批量 DELETE     │
  │                   │                  │                │                  │ ③ 批量 UPDATE 计数│
  │                   │                  │                │                  │ ④ 批量 INSERT thumb
  │                   │                  │                │                  │─────────────────▶│
  │                   │                  │                │   事务提交后 ack  │                  │
  │                   │                  │                │◀─────────────────│                  │
```

### 17.3 时间线状态快照（U 点赞 B）

| 时刻 | `thumb:{U}` Hash | `thumb-topic` | `thumb` 表 | `blog.thumbCount` | 客户端/读接口看到的 |
| --- | --- | --- | --- | --- | --- |
| T0 请求前 | 无 `B` 字段 | — | 无 (U,B) 行 | N | `hasThumb=false`，计数 N |
| T1 Lua 返回 1 | `B → 1` | — | 无 | N | （请求仍在进行） |
| T2 HTTP 返回 | `B → 1` | 事件已入队 | 无 | N | 接口返回 true；前端本地计数 N+1 |
| T3 消费者处理中 | `B → 1` | 已投递 | 事务内：插入 (U,B) + 计数 +1 | 仍 N（未提交） | 其他客户端刷新可能看到 N |
| T4 事务提交 + ack | `B → 1` | 已消费 | 有 (U,B) 行 | N+1 | `hasThumb=true`，计数 N+1 |
| T5 若要取消 | `B` 字段删除 | 新 DECR 事件 | 行删除 | N | 与点赞对称 |

**关键结论**：`hasThumb` 的"我赞过"是 Redis 强实时（T1 后立刻可见）；`thumbCount` 是 DB 最终一致（T4 后才准）；用户自己的界面靠前端本地 +1 补丁保持"即时反馈"。

### 17.4 取消点赞与点赞的差异

| 步骤 | 点赞 | 取消 |
| --- | --- | --- |
| Lua 判断 | `HEXISTS == 1` → `-1`（已赞） | `HEXISTS == 0` → `-1`（未赞） |
| Lua 写入 | `HSET ... 1` | `HDEL ...` |
| 事件类型 | `INCR` | `DECR` |
| 发送失败回滚 | `HDEL`（删标记） | `HSET ... true`（恢复标记） |
| 消费端 | 插入 thumb + 计数 `+1` | 删除 thumb + 计数 `-1` |

### 17.5 故障矩阵（按发生位置）

| # | 故障点 | 用户看到 | 数据状态 | 兜底 |
| --- | --- | --- | --- | --- |
| 1 | Redis 不可用，Lua 抛异常 | HTTP 200 + `code=50001` | 无变化 | 无降级，需客户端重试 |
| 2 | Lua 成功、`sendAsync` 失败 | 前端已显示成功 | Redis 标记被异步删除（可能失败），DB 无 | 用户刷新后重试；对账可补（若 Redis 残留） |
| 3 | 消息入队成功、消费前 broker/消费者宕机 | 无感 | Redis 已标、DB 无 | Pulsar 持久化 + 重启后重投；超时进 DLQ；对账补 |
| 4 | 消费抛异常（DB 故障/唯一键冲突） | 无感 | 整批事务回滚 | nack → backoff 重投（1s→60s ×2）→ 3 次后 DLQ |
| 5 | 事务提交成功、ack 失败 | 无感 | DB 已写 | 重投 → 重复 INCR 撞唯一索引 → 回滚重试 → DLQ（计数不会重复加，因事务回滚） |
| 6 | DECR 重复消费 | 无感 | `thumbCount` 多减一次 | **没有任何兜底**（对账不修计数） |
| 7 | 消息乱序（分区 topic 无 key） | 偶发状态错 | 最终状态可能反了 | 当前 topic 未分区时不会发生；扩容分区后需按 (userId,blogId) 设 key |
| 8 | Redis 丢数据 | `hasThumb=false` | DB 有行、Redis 无 | 用户可再次点赞 → 唯一索引挡行、计数多 +1；无重建任务 |
| 9 | 对账补发的事件再次消费失败 | 无感 | DB 仍缺 | 进 DLQ，仅日志告警 |

### 17.6 这条链路涉及的配置清单

| 配置 | 值 | 生效情况 |
| --- | --- | --- |
| topic / subscription | `thumb-topic` / `thumb-subscription` | ✅ 硬编码在注解 |
| subscriptionType | `Shared` | ✅ 多实例竞争消费 |
| schema | `SchemaType.JSON` | ✅ |
| batch | `true` | ✅ 批监听 |
| 批接收策略 | `maxNumMessages=1000` / `timeout=10s` | ❌ `consumerCustomizer` 被注释 + 多 listener，未生效 |
| NACK 重投 | 1s→60s，×2 | ✅ |
| ACK 超时重投 | 5s→300s，×3 | ⚠️ 未设置 `ackTimeout`，该 backoff 实际不会被触发 |
| 死信 | `thumb-dlq-topic`，最多重投 3 次 | ✅；DLQ 消费者只打日志 |
| 消费者并发 | 默认 1 | 未调优 |
| 事务 | `@Transactional` 包整批 | ✅ |

---

## 18. MQ 选型：为什么是 Pulsar，而不是 Kafka / RocketMQ / RabbitMQ

### 18.1 Pulsar 是什么

Apache Pulsar 是"云原生分布式消息与流平台"：2013 年起源于 Yahoo 内部，2016 年开源，2018 年成为 Apache 顶级项目。它不是单纯的"消息队列"，设计目标是**把队列（queue）和流（stream）统一到一套系统**里。

体系结构（和 Kafka 最大的不同）：

```
            ┌─────────────┐   ┌─────────────┐   ┌─────────────┐
  生产者 ──▶ │   Broker     │   │   Broker     │   │   Broker     │  ← 无状态，可水平扩
            └──────┬──────┘   └──────┬──────┘   └──────┬──────┘
                   │                 │                 │
            ┌──────▼─────────────────▼─────────────────▼──────┐
            │        BookKeeper（Bookie 集群，持久化存储）      │
            └──────────────────────────────────────────────────┘
                   ▲
            ┌──────┴──────┐
            │ ZooKeeper / etcd（元数据） │
            └─────────────┘
```

核心概念：

- **租户/命名空间**：`tenant/namespace/topic` 三级，天然多租户；
- **topic 与 subscription 解耦**：一个 topic 可以被多个 subscription 各自消费，每个 subscription 有自己的 cursor（消费位点）和积压，互不影响——这是 Kafka consumer group 模型没有的；
- **四种订阅类型**：`Exclusive`（独占，流式）、`Failover`（主备）、`Shared`（多消费者轮询，队列语义）、`Key_Shared`（按 key 分发给固定消费者，保证同 key 有序）；
- **单条 ack / 累计 ack / nack**：可以只确认一条消息，未确认的消息可以按 backoff 重新投递；
- **原生死信队列（DLQ）与重投策略**：`deadLetterPolicy`（最大重投次数 + DLQ topic）、`negativeAckRedeliveryBackoff`、`ackTimeoutRedeliveryBackoff` 是客户端/服务端内置能力；
- **存储计算分离**：Broker 无状态，数据落在 BookKeeper 的 ledger/segment 上；扩 Broker 不用搬数据；
- **分层存储**：冷数据可 offload 到 S3/HDFS；**异地复制**：跨集群异步复制；**Schema**：内置 schema registry；**延迟消息**：`deliverAfter/deliverAt` 原生支持。

### 18.2 这个项目实际用到了 Pulsar 的哪些能力

| 能力 | 代码位置 | 用途 |
| --- | --- | --- |
| `SubscriptionType.Shared` | `ThumbConsumer.java:44` | 多实例竞争消费（队列语义） |
| `batch = true` | `ThumbConsumer.java:43` | 批量聚合消费 |
| `SchemaType.JSON` | `ThumbConsumer.java:42` | `ThumbEvent` 的序列化 |
| `negativeAckRedeliveryBackoff` | `ThumbConsumer.java:47` + `ThumbConsumerConfig.java:35-44` | 消费失败指数退避重投 |
| `ackTimeoutRedeliveryBackoff` | `ThumbConsumer.java:49` + `ThumbConsumerConfig.java:48-56` | ack 超时重投（**但没配 ackTimeout，实际不生效**） |
| `deadLetterPolicy` | `ThumbConsumer.java:51` + `ThumbConsumerConfig.java:58-66` | 重投 3 次进 `thumb-dlq-topic` |
| `PulsarTemplate.sendAsync` | `ThumbServiceMQImpl.java:64` | 异步发送事件 |

**没用到的 Pulsar 高级能力**：多租户、`Key_Shared`/message key 顺序、分层存储、异地复制、延迟消息、事务消息、schema 演进、多 subscription 分流。也就是说，Pulsar 在这个项目里主要被当成"支持单条 ack + 原生 DLQ + 重投 backoff 的高吞吐队列"在用。

### 18.3 为什么不用 Kafka（技术维度对比）

先给结论：**这个点赞场景用 Kafka 完全可行，很多公司也会用 Kafka。Pulsar 不是"必须"，而是"在这个场景上更贴"。**

| 维度 | Pulsar | Kafka |
| --- | --- | --- |
| 消费模型 | topic + 多 subscription，每个 subscription 独立 cursor；Shared 订阅天然队列语义 | consumer group + offset；一个分区同一时刻只给组内一个消费者 |
| 单条确认 | **原生单条 ack/nack**，失败消息可单独重投 | 以 offset 提交为主；批内单条失败要靠 `BatchListenerFailedException`/seek/重试 topic，较绕 |
| 重试与死信 | **原生 DLQ + 指数 backoff + ack 超时重投**，配置即可 | 客户端实现：Spring Kafka 的 `DefaultErrorHandler` + `DeadLetterPublishingRecoverer` + 重试 topic，或自己写 |
| 队列 vs 流 | 一套系统统一（Shared / Exclusive / Key_Shared） | 以流/日志为主，队列语义靠 consumer group 模拟 |
| 存储架构 | Broker 无状态 + BookKeeper 存储，计算存储分离，扩容 Broker 不搬数据 | 分区日志与 Broker 绑定，扩容要 reassign 分区（KRaft 后元数据简化，但分区模型不变） |
| 多租户 / 异地复制 / 分层存储 | 原生 | 多租户靠 topic 命名约定；异地复制用 MirrorMaker；分层存储较新（KIP-405） |
| 延迟消息 | 原生 `deliverAfter` | 不支持（要自己用时间轮/外部调度） |
| 生态 / 人才 / 托管 | 中等；StreamNative、Datastream 等 | **最大**：Confluent、MSK、Flink/Spark 连接器、运维人才、资料 |
| 运维复杂度 | 高（Broker + BookKeeper + 元数据存储三类组件） | 中（KRaft 后少一个 ZooKeeper） |
| 客户端资源 | 通常比 Kafka 客户端重一些 | 轻量、成熟 |

**对这个"点赞事件流"来说，Pulsar 最实在的收益是前三条**：

1. 点赞事件是"一条一条"的，失败往往是个别消息（比如某条撞唯一键），Pulsar 的**单条 nack + backoff** 比 Kafka "整批 offset 重放"更精细；
2. 教程里的"聚合消费 + 重试 + 死信"三章，Pulsar 用注解 + 几个 Bean 就配完了，Kafka 要写 `DefaultErrorHandler`、DLT 发布器、重试 topic；
3. 以后如果要做"同一 topic 既给实时消费者、又给离线/对账消费者"，Pulsar 的多 subscription 直接支持，Kafka 要靠多个 consumer group（也支持，但 Pulsar 的 cursor/积压管理更直观）。

**Kafka 的优势同样明显**：吞吐上限高、生态最全、资料和人才最多、托管服务最成熟、Flink/Spark 集成最好。企业里"已经有 Kafka 集群"时，为了点赞这一个场景换 Pulsar 基本不值得。

### 18.4 为什么不用 RocketMQ / RabbitMQ / Redis Stream

| MQ | 特点 | 为什么这个项目没选（推测/权衡） |
| --- | --- | --- |
| **RocketMQ** | 阿里系，原生重试队列 `%RETRY%`、死信 `%DLQ%`、事务消息、顺序消息；4.x 延迟消息 18 个固定级别，5.x 支持定时消息 | 能力上完全够用，且和国内电商场景契合；但教程选题时会考虑差异化，Pulsar 的"队列+流统一"叙事更贴合"亿级流量架构"主题 |
| **RabbitMQ** | AMQP，路由（exchange）能力最强，quorum queue 提升可靠性，RabbitMQ Streams 补高吞吐 | 吞吐和堆积能力不如 Kafka/Pulsar；"亿级流量点赞"这种事件流场景不是它的主场 |
| **Redis Stream** | `XADD/XREADGROUP/XACK`，消费组 + PEL，部署最轻 | 持久化/堆积/多副本能力取决于 Redis 部署，不适合当核心事件总线；项目里 Redis 已经承担点赞状态，再用它扛 MQ 职责会放大故障域 |
| **Kafka** | 见上表 | 完全可行；生态最好，但单条重试/DLQ 要客户端补 |

### 18.5 诚实的结论

1. **没有技术上的必然性**：点赞事件（写事件 → 批量消费 → 落库 → 失败重试）用 Kafka、RocketMQ 都能做，用 Pulsar 只是某些点更顺手。
2. **教学项目的选型还叠加了两个因素**：① 技术差异化（Kafka/RocketMQ 教程太多，Pulsar 更"新"）；② 章节对应（Pulsar 的 Shared 订阅、DLQ、重投 backoff 正好对应"聚合消费/重试/死信"这几章，代码量小、演示效果好）。
3. **企业选型通常由基础设施决定**：公司已有 Kafka/MSK → 用 Kafka；阿里云生态 → RocketMQ；需要极致低延迟/路由 → RabbitMQ；要"队列+流+多租户+异地复制"且团队能扛 BookKeeper 运维 → Pulsar。
4. **这个项目只用了 Pulsar 的皮毛**：batch 策略没生效、ackTimeout 没配、没用 message key/Key_Shared 保证顺序、没用多 subscription、没用分层存储——所以"选 Pulsar"的理由在代码里只兑现了一半。

### 18.6 如果换成 Kafka，代码要改什么

| Pulsar 现状 | Kafka 等价实现 |
| --- | --- |
| `PulsarTemplate.sendAsync(topic, event)` | `KafkaTemplate.send(topic, key, event)`，`key = userId + ":" + blogId`（同 key 进同分区，保证同用户有序），`acks=all`、`enable.idempotence=true` |
| `@PulsarListener(... batch=true ...)` | `@KafkaListener(topics="thumb-topic", groupId="thumb-group", batch="true")`，`AckMode.MANUAL` / `MANUAL_IMMEDIATE` |
| `negativeAckRedeliveryBackoff` | `DefaultErrorHandler` + `ExponentialBackOff` + `DeadLetterPublishingRecoverer`（发到 `thumb-dlt`） |
| `deadLetterPolicy → thumb-dlq-topic` | DLT topic `thumb-dlt`，配合 `@KafkaListener(topics="thumb-dlt")` |
| `SubscriptionType.Shared` | consumer group（天然队列语义） |
| 单条 nack | 批监听里抛 `BatchListenerFailedException(index)`（Spring Kafka 2.8+），或拆成单条监听 |
| 多 subscription | 多个 consumer group |
| Pulsar 事务消息 | Kafka 事务（`KafkaTransactionManager`）+ 幂等 producer |

> 无论换哪个 MQ，**事件幂等（eventId + 去重表）、计数对账、发送侧兜底**都要自己做——MQ 只解决"投递与重投"，解决不了业务一致性。

---

## 19. 功能地图：已经看过 / 还没看 / 根本没实现

### 19.1 已经讲透的（对应章节）

| 主题 | 章节 |
| --- | --- |
| 写链路（Controller→Lua→Pulsar） | §4、§17 |
| 消费端聚合落库、重试、DLQ | §6、§17 |
| 读链路（hasThumb / 列表 multiGet） | §7 |
| Redis Key / Hash 设计 / 编码 | §5 |
| 三套实现与演进 | §3、§12 |
| 定时同步 / 补偿 / 对账 | §8 |
| 本地热点缓存（HeavyKeeper+Caffeine） | §9 |
| 前端点赞交互 | §10 |
| 可观测性与压测 | §11 |
| MQ 选型（Pulsar vs Kafka） | §18 |
| 企业级差距与改进 | §16 |

### 19.2 代码在仓库里、但还没细看的部分

1. **登录 / 会话全链路**：`Login.vue`（输入任意数字 ID 登录）、`router/index.js`（只有设置 title 的守卫，**没有鉴权拦截**）、`LoginBadge`、`user.js`（`restoreLogin` 每次刷新都重新 GET login）、Spring Session 的序列化/过期/登出。**后端没有 logout 接口**，前端 `clearUser()` 只清 localStorage 和 store，Redis 里的 session 还在。
2. **博客内容模块**：后端只有读接口（`/blog/list`、`/blog/get`），**没有发布/编辑/删除/分页**；前端 `Home.vue` / `BlogDetail.vue` / `BlogCard.vue` 的渲染细节、`utils` 里的日期/截断/防抖、`blogStore` 的浏览历史（`addToHistory/getRecentHistory` 是**死代码**）、`Home.vue` 里 `useVirtualList` 导入未使用。
3. **基础设施配置**：`BaseResponse/ErrorCode/ResultUtils/GlobalExceptionHandler`、`JsonConfig`（Long→String）、`RedisConfig`（Jackson 序列化）、`CorsConfig`、`application.yml`（knife4j/actuator/端口/`/api` 前缀）、`logback.xml`（只有控制台 + `org.springframework.web` DEBUG）、`pom.xml`/`mvnw`。
4. **前端工程化**：`main.js`（Pinia/Router 装配）、`App.vue`、`style.css` + Tailwind/PostCSS 配置、`types/api.js`（JSDoc 类型）、`ApiLoader`（全屏 loading 遮罩）、`NotFound.vue`、`HelloWorld.vue`（脚手架残留，没有任何引用）、`index.html`、`vite.config.js`（**没有 dev proxy**）。
5. **测试与压测**：`ThumbBackendApplicationTests`（`contextLoads` 打印三张表、`addUser` 造 5 万用户、`testLoginAndExportSessionToCsv` 用 MockMvc 登录并导出 `userId,sessionId` 给 JMeter）。仓库里**没有 JMeter 脚本**。
6. **Pulsar demo**：`demo/PulsarBootHelloWorld.java`——`ApplicationRunner` 发 1 万条空事件的 Bean 被注释掉；但类上 `@Configuration` + 方法上 `@PulsarListener(listen)` **仍然生效**，订阅 `hello-pulsar-topic`。这也意味着项目实际有 **3 个** `@PulsarListener`（batch、DLQ、demo），批接收 customizer 的自动装配彻底没戏。
7. **git 分期代码快照**：12 个提交对应一期~九期，`git show <commit>` 可以逐期看当时的代码；最值得看的是 `b5695f9`（1.3 基础版）、`37fa69b`（2.1 Redis）、`cdfc0bd`（3.1 Lua+定时）、`0326a9c`（4.1 热点缓存）、`2aa66f6`（5.1 MQ）。
8. **`_work/` 嵌套项目**：`expand/yu-like/_work/live_app` 是 **live_app 的全量副本**，外加 `live-room-like.patch`（113KB）和 `docs/living-room-like.md`。这是把点赞方案接进 live_app 的另一套实现：Dubbo 的 `live-app-like-interface/provider`、`Redis + Lua`、`RocketMQ` 异步落库、`insert ignore` 幂等、`LikeReconcileJob` 对账。**它不是 yu-like 本体**，但很可能是你下一步要对照/移植的对象。

### 19.3 项目"根本没实现"的功能（产品视角）

点赞系统常见但仓库里没有的：内容发布/编辑/删除、分页/搜索/排序/推荐流、我的点赞列表、关注/粉丝/用户主页、排行榜/热榜（Redis ZSet 场景）、互动通知、评论回复、防刷/限流、后台管理/审核、用户注销与数据删除、图片上传/对象存储、多租户、国际化、网关/注册中心（README 的 Nginx 只是部署层）、Docker/CI、Grafana 看板与 Alertmanager 规则。

### 19.4 建议的"接着看"顺序

1. `_work` 里的 live_app 集成版（如果你要把这套方案用到 live_app）；
2. 登录 / Session 全链路（点赞依赖它，而且有安全坑）；
3. git 分期 diff（1.3 → 2.1 → 3.1 → 4.1 → 5.1 五个转折）；
4. 前端完整页面（Login/Home/BlogDetail/NotFound + router + Tailwind）；
5. 测试与压测（导 session CSV + 自建 JMeter 脚本）；
6. 部署/可观测配置（仓库里没有，需要自己补）。

---

## 附：关键文件索引

后端（`expand/yu-like/src/main/java/com/yuyuan/thumb/`）：

- 入口/接口：`controller/ThumbController.java`、`controller/BlogController.java`、`controller/UserController.java`
- 生效实现：`service/impl/ThumbServiceMQImpl.java`
- 历史实现：`service/impl/ThumbServiceRedisImpl.java`、`service/impl/ThumbServiceImpl.java`
- Lua 与 Key：`constant/RedisLuaScriptConstant.java`、`constant/ThumbConstant.java`、`util/RedisKeyUtil.java`
- 消费端：`listener/thumb/ThumbConsumer.java`、`listener/thumb/msg/ThumbEvent.java`、`config/ThumbConsumerConfig.java`
- 读链路：`service/impl/BlogServiceImpl.java`、`model/vo/BlogVO.java`
- 定时任务：`job/SyncThumb2DBJob.java`、`job/SyncThumb2DBCompensatoryJob.java`、`job/ThumbReconcileJob.java`
- 本地缓存：`manager/cache/CacheManager.java`、`HeavyKeeper.java`、`TopK.java`、`Item.java`
- 配置：`config/RedisConfig.java`、`config/JsonConfig.java`、`config/CorsConfig.java`、`resources/application.yml`
- 数据：`sql/create_table.sql`、`resources/mapper/BlogMapper.xml`、`resources/mapper/ThumbMapper.xml`
- 压测/测试：`src/test/java/com/yuyuan/thumb/ThumbBackendApplicationTests.java`

前端（`expand/yu-like/thumb-front/src/`）：

- 组件：`components/ThumbButton.vue`、`components/BlogCard.vue`、`views/Home.vue`、`views/BlogDetail.vue`
- 状态：`stores/thumb.js`、`stores/blog.js`、`stores/user.js`
- 网络：`api/services.js`、`api/request.js`
