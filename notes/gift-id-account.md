# 礼物 / 分布式 ID / 账户充值 —— 代码考古笔记

> 范围：live-app-gift-provider、live-app-gift-interface、live-app-id-generate-provider、live-app-id-generate-interface、
> live-app-account-provider、live-app-bank-provider、live-app-bank-api、live-app-bank-interface、live-app-provide、
> live-app-framework/mq-starter，以及被牵连到的 live-app-api 礼物/支付入口、live-app-gateway 鉴权链。
> 方式：只读源码 + git 历史（HEAD = `abf19f6 完成了支付相关功能`），未编译、未启动，结论均为静态阅读。
> 仓库无任何 `.sql` 文件（`git log --all -- '*.sql'` 为空），表结构由 PO 注解 + Mapper 内嵌 SQL + 枚举反推，已标注"还原"。

## 0. 速览：这条链的真实状态

| 环节 | 现状 | 证据 |
| --- | --- | --- |
| 送礼 HTTP 入口 | 有 | `live-app-api/src/main/java/org/example/live/user/api/controller/GiftController.java:42` |
| 投递 RocketMQ | 有，无事务、异常吞掉 | `live-app-api/.../Service/Impl/IGiftServiceImpl.java:66-76` |
| 礼物消费端 | 类写了但没注册成 Bean，且订阅 topic 与生产 topic 不一致 | `live-app-gift-provider/.../consumer/SendGiftConsumer.java:34,57` |
| 余额扣减 | Redis 先扣 + 线程池异步写 DB，`@Transactional` 自调用失效 | `live-app-bank-provider/.../Impl/QiyuCurrencyAccountServiceImpl.java:104-144` |
| 礼物流水落库 | 无调用方 | `live-app-gift-provider/.../Rpc/GiftRecordRpcImpl.java:20-23` |
| 礼物榜/贡献值/主播收益 | 完全没有代码 | 全仓库 grep `贡献/榜单/rank/收益` 无业务实现 |
| 账户初始化 | 没有调用点，新用户不会建余额账户 | `IQiyuCurrencyAccountRpc.insertOne` 仅 RpcImpl 自实现 |
| 支付下单/回调 | 有骨架；回调无验签、无金额校验、无状态机幂等 | `live-app-bank-provider/.../PayOrderServiceImpl.java:82-128` |
| 分布式 ID | 号段模式，思路成立但实现有硬伤 | `live-app-id-generate-provider/.../IdBuilderServiceImpl.java` |

**结论：送礼链路的"异步化设计"只完成了 API 侧投递，消费侧静态不可达；ID 生成器号段思想正确，
但 `step` 从未赋值、表名不一致、无兜底，属于"能讲不能跑"。** 下文分"设计意图"与"实际代码"两条线写。

## 1. 送礼链路（Gift）

### 1.1 HTTP 入口 → Dubbo 调用

- 入口 `POST /gift/send`：`live-app-api/src/main/java/org/example/live/user/api/controller/GiftController.java:42-49`；
  业务层 `IGiftServiceImpl.sendGift`：`live-app-api/.../Service/Impl/IGiftServiceImpl.java:53-77`。
- 第 1 步不查余额，而是查礼物配置：`giftConfigRpc.getByGiftId(giftId)`（Dubbo，
  `live-app-gift-provider/.../Rpc/GiftConfigRpcImpl.java:22-25`）。provider 先查 Redis
  `gift:config:{giftId}`（TTL 60 min），miss 才查 `t_gift_config` 并回填：
  `live-app-gift-provider/.../Service/Impl/GiftConfigServiceImpl.java:31-55`。
- 校验只有"礼物存在"（`IGiftServiceImpl.java:55`）：不校验发送者余额、不校验收礼人是否在房间、不校验自送。
  `IGiftServiceImpl.java:41-42` 注入了 `IQiyuCurrencyAccountRpc` 却从未使用——余额前置校验的坑位留了没填。
- 发送者取网关透传的 `LiveRequestContext.getUserID()`（:59），不信任前端 `GiftReqVO.senderUserId`，这点是对的。

### 1.2 事务边界与余额扣减

**整条链路没有跨服务事务**，逐层看：

1. API 层 `sendGift` 无 `@Transactional`、不写 DB（只读配置 + 发 MQ），所以"消息在事务内还是事务后发"不成立——前面没有事务。
2. gift-provider 消费端 `SendGiftConsumer` 无 `@Transactional`；扣款是一次 Dubbo 调用：
   `SendGiftConsumer.java:67-71` → `QiyuCurrencyAccountRpcImpl.consumeForSendGift` →
   `live-app-bank-provider/.../Impl/QiyuCurrencyAccountServiceImpl.java:104-119`。
3. `consumeForSendGift` 本身无事务：先 `getBalance`（:109-113），再 `decr`（:117）；
   `decr` **先改 Redis、再丢线程池异步刷 DB**：`redisTemplate...decrement` 在 :71，`execute` 在 :74-79。
4. 真正写 DB 的 `decrBalanceByDb` / `incrBalanceByDb` 上有 `@Transactional(rollbackFor = Exception.class)`
   （:122、:134），但都是**同类自调用**（`decr` 调 `decrBalanceByDb`），Spring AOP 代理被绕过，事务不生效；
   且执行线程是线程池线程，本就不在请求事务上下文里。

扣的是哪张表：

- 余额表 `t_qiyu_currency_account.current_balance`，主键 `user_id`
  （`live-app-bank-provider/.../dao/Po/QiyuCurrencyAccountPO.java:16-26`，`@TableId(type = IdType.INPUT)`）。
- 流水表 `t_qiyu_currency_trade`：`QiyuCurrencyTradeServiceImpl.insertOne` 写 `num = -price`、
  `type = SEND_GIFT_TRADE(0)`（`QiyuCurrencyAccountServiceImpl.java:131`，`TradeTypeEnum.java:10`）。

Redis 预扣：用了，key `account:balance:{userId}`（`liveBankRedisKey.java:13`），流程是"Redis 同步扣 → DB 异步扣"。
但：`decr` 只在 `hasKey` 为真时才扣（:70）；`getBalance` miss 时读 DB 回填 30 min（:99），扣减后又把 TTL 改成 5 min（:72）；
`getBalance` 用 `selectById(userId)`（:94），无账户行时写 `-1` 空值缓存（:96）。而账户行没人创建（见 §3.1），
所以新用户送礼恒定"用户余额不足"。

并发：`getBalance → decr` 是 TOCTOU，没有 Lua、没有扣减前原子判断、没有分布式锁；余额 10、两笔各 10 都能过判，
Redis 扣成 -10。DB 侧 `selectById + updateById`（:124-129）是读改写，并发丢更新。线程池
`2/3/30s/ArrayBlockingQueue(100)` + 默认 `AbortPolicy`（:34-40），队列满时抛异常：Redis 已扣、DB 没扣、请求 500。

### 1.3 RocketMQ 生产

- topic 常量 `send_gift_service_topic_name`（`live-app-common-interface/.../Topic/sendGiftServiceTopicName.java:10`）。
- 消息体 `SendGiftMqDto`：`userId、giftId、price、receiverId、roomId、uuid、url`
  （`live-app-bank-interface/.../Dto/SendGiftMqDto.java:12-20`）；`price` 为礼物金币价，
  `uuid` 是 API 侧 `UUID.randomUUID()`，注释写明"防重复发送"。
- 发送：`new Message()` 只 `setTopic` + `setBody`（`IGiftServiceImpl.java:66-68`），**无 `setTags`、无 `setKeys`**；
  `mqProducer.send(message)` 同步发送（:71），异常只 `LOGGER.info` 后吞掉（:73-75），对外仍 `return true`（:76）。
- 发送时机：查完礼物配置后直接发，前面**没有本地事务**，因此既非"事务内发"也非"事务后发"；
  没有 RocketMQ 事务消息（`TransactionMQProducer`/`sendMessageInTransaction`），没有本地消息表（outbox），
  没有发送失败告警/落库补偿。唯一"失败处理"是生产者内部
  `retryTimesWhenSendFailed / retryAnotherBrokerWhenNotStoreOK`
  （`live-app-framework/mq-starter/.../producer/RocketMqProducerConfig.java:36-42`），
  且 `rocketmq.producer.*` 在所有 yml 里都查不到，运行时配置来源不明。
- 生产者装配：`RocketMqProducerConfig` 在包 `com.example.mqstarter.producer`，但 mq-starter 的
  `AutoConfiguration.imports` 写的是 `org.example.mq.starter.producer.RocketMQProducerConfig`
  （`live-app-framework/mq-starter/src/main/resources/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports:1-3`），
  包名对不上；各 provider 启动类只 `@SpringBootApplication`（默认扫自己的包），也无额外 `@Import`。

### 1.4 消费端：组、职责、做了什么

- 消费组 `rocketmq.consumer.groupName + "_SendGiftConsumer"`
  （`live-app-gift-provider/.../consumer/SendGiftConsumer.java:51`）。
- 订阅 `ImCoreServerProviderTopicNames.LIVE_APP_IM_BIZ_MSG_TOPIC`（:57），常量值 `live_app_im_biz_msg_topic`
  （`live-app-common-interface/.../ImCoreServerProviderTopicNames.java:13`），**与生产 topic 不一致**，收不到消息。
- 订阅表达式是空格 `" "`（不是 `*` 也不是具体 tag），生产端又没设 tag，写法可疑；同工程其它消费者也这么写
  （`live-app-msg-provider/.../ImMsgConsumer.java:45`）。
- 消费者实际动作（`SendGiftConsumer.java:58-93`）：
  1. 反序列化 `SendGiftMqDto`（:60）；
  2. Redis 幂等锁 `gift:config:lock:{uuid}`，`setIfAbsent(..., -1, 5, MINUTES)`（:61-62），拿不到就 `continue`（:63-66）；
  3. 调 `currencyAccountRpc.consumeForSendGift` 扣余额（:67-71）；
  4. 按结果发 IM（:72-90）：成功 → 发给收礼人 `receiverId`，bizCode `5556`，body `{"url": svgaUrl}`
     （`live-app-im-core-server-interface/.../constants/ImMsgBizCodeEnum.java:12`）；
     失败 → 发给送礼人 `userId`，bizCode `5557`，body `{"msg": 余额不足}`；
     经 `imRouterRpc.sendMsg`（:90）走 Dubbo → IM Router；
  5. 返回 `CONSUME_SUCCESS`（:92）。
- **没做**：礼物流水落库（`IGiftRecordRpc.insertOne` 全仓库无调用）、礼物榜/贡献值（无任何 ZSet/聚合代码）、
  主播收益（无分成逻辑）、消费去重表（只有 Redis 锁）。
- IM 真实路径：`ImRouterServiceImpl.sendMsg`（`live-app-im-router-provider/.../Impl/ImRouterServiceImpl.java:38-52`）：
  校验 `userId > 1000 && appId > 10000`（:41-43），从 Redis 取 `IM_BIND_IP_KEY + userId + appId`（:45），
  取不到直接抛异常（:46-48），再 `RpcContext.set("IP", serverIp)` 走自定义 Dubbo 路由到 IM 实例。
  所以特效依赖"收礼人此刻已连上 IM"，离线就抛异常（见 §1.5）。
- 成功消息只发给 `receiverId`，注释 `//TODO 礼物特效全部可见`（:75）——"全房间广播"未实现。

### 1.5 幂等、顺序、重试、死信

- 幂等：只有 Redis 锁 `gift:config:lock:{uuid}`（`GiftRedisKeyConstants.java:18`），TTL 5 min，**成功不删除**；
  请求级 uuid 由 API 生成，无 DB 唯一键兜底，也没有"流水表唯一索引"这种强幂等。
- 失败语义：拿不到锁 `continue` 后仍 `return CONSUME_SUCCESS`——消息被 ack 丢弃。若消费者在"拿到锁之后、扣款之前"
  宕机，重投会被锁挡住 → 永久丢一次送礼；Redis 重启丢锁则可能重复扣款。
- 顺序：`MessageListenerConcurrently`（并发监听）+ 无 tag/key + 默认多队列 → **完全不保证顺序**，无顺序消息，
  也不按 userId/roomId 选队列。
- 重试/死信：业务分支全返回 `CONSUME_SUCCESS`；异常路径会触发 RocketMQ 重试但被锁挡住；
  没有 `maxReconsumeTimes`、没有 `%DLQ%` 死信处理、没有失败补偿任务。
  `ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET`（:55）对新消费组会从最早位点回放历史，对老组无效。
- 消息无 msgId 去重：`SendGiftMqDto` 无 msgId，`Message` 也没 `setKeys(uuid)`，MQ 控制台无法按业务单号检索。

### 1.6 接口响应耗时降低的具体点

设计上做了"三层异步"，这是送礼讲性能的落点：

1. 请求线程只做两件事：查礼物配置（Redis 命中即返回，miss 才查 DB + 回填 60 min，`GiftConfigServiceImpl.java:36-53`）
   + 同步发 MQ（`IGiftServiceImpl.java:66-76`）。余额校验、扣减、流水、IM 推送全部移出请求线程。
2. 扣款链路内再异步：`consumeForSendGift` 只同步改 Redis，DB 的 update balance + insert trade 丢线程池
   （`QiyuCurrencyAccountServiceImpl.java:56-63`、:74-79）。
3. 支付入账也异步：回调里 `currencyAccountService.incr(...)`（`PayOrderServiceImpl.java:124`）同样是"Redis 同步 + DB 线程池"。
4. 礼物列表 `queryGiftList` 直接查 DB（`GiftConfigServiceImpl.java:58-63`），无列表缓存，不在优化范围内。

代价（面试主动说）：`consumeForSendGift` 在 Redis 扣成功就返回成功、IM 立即下发，DB 可能还没扣；
异步任务被拒/进程崩溃就是"用户看到特效、余额没扣"的资损窗口。要低 RT 又不丢，应改
`sendOneWay`/`asyncSend` + 本地消息表 + 消费端 DB 唯一键幂等，把"扣款成功"的确认点放在 DB 事务提交之后。

### 1.7 礼物配置与流水数据结构 / 榜单

- `t_gift_config`（`GiftConfigPO.java:16-27`）：`gift_id`(AUTO)、`price`、`gift_name`、`status`、`cover_img_url`、
  `svga_url`、`create_time`、`update_time`。`price` 是金币价，`svga_url` 是特效动画地址（消费端塞给前端播放）。
- `t_gift_record`（`GiftRecordPO.java:17-28`）：`id`(AUTO)、`user_id`、`object_id`、`source`、`price`、`price_unit`、
  `gift_id`、`send_time`。**没有 room_id、没有 anchor_id**——这张表天生做不了"直播间礼物榜"。
- 结论：礼物榜/贡献值当前不存在。要做至少需 `ZINCRBY gift:rank:{roomId}:{period}` 实时榜 + 给 `t_gift_record`
  补 `room_id/receiver_id` 落库对账 + 异步聚合榜单表；主播收益还要 `t_anchor_income` 与分成比例，全部缺失。
- `GiftRecordRpcImpl`（`live-app-gift-provider/.../Rpc/GiftRecordRpcImpl.java:15-23`）只有定义和实现，无调用方。

## 2. 分布式 ID 生成器（号段模式）

### 2.1 模块与暴露方式

- 接口 `IdBuilderRpc`（`live-app-id-generate-interface/.../interfaces/IdBuilderRpc.java:9-24`）两个方法：
  `increaseSeqId(code)`（有序，区间递增）、`increaseUnSeqId(code)`（无序）。
- `IdTypeEnum.USER_ID(1, "用户id")`（`live-app-id-generate-interface/.../Enum/IdTypeEnum.java:10`）。
  **这个 1 就是号段表主键 id，不是"类型编码"**——接口参数叫 `code`，实际是配置行主键。
- 暴露方式：纯 Dubbo `@DubboService`（`live-app-id-generate-provider/.../rpc/IdBuilderRpcImpl.java:14-28`）。
  **业务侧无本地缓存/批量预取**，注册时一个用户一次 RPC；号段缓存只在 provider 内存。
  provider 是独立应用（`live-id-provider`，Dubbo 端口 9098，`live-app-id-generate-provider/src/main/resources/application.yml:8-15`），
  库是 `live_app_common`（:4），与用户库 `live-app` 分离。

### 2.2 号段表 DDL（还原）

仓库无 SQL，以下按 `IdBuilderPO`（`live-app-id-generate-provider/.../dao/po/IdBuilderPO.java:20-69`）字段
和 Mapper 里写死的表名 `live_app_common.t_id_generate_config`（`.../dao/mapper/IdBuilderMapper.java:21-30`）还原：

```sql
-- 还原版（表名/字段以 Mapper SQL 为准；DDL 原文不在仓库）
CREATE TABLE `t_id_generate_config` (
  `id`             int      NOT NULL AUTO_INCREMENT COMMENT '号段配置主键，也是业务方传的 code',
  `remark`         varchar(255)     DEFAULT NULL,
  `init_num`       bigint   NOT NULL DEFAULT 1    COMMENT '初始值（代码未使用）',
  `step`           int      NOT NULL DEFAULT 1000 COMMENT '步长/号段大小',
  `is_seq`         tinyint  NOT NULL DEFAULT 0    COMMENT '1=有序号段，0=无序号段',
  `current_start`  bigint   NOT NULL DEFAULT 0    COMMENT '当前段起点',
  `next_threshold` bigint   NOT NULL DEFAULT 0    COMMENT '当前段终点（右开）',
  `id_prefix`      varchar(64)      DEFAULT NULL COMMENT '业务前缀（代码未使用）',
  `version`        int      NOT NULL DEFAULT 0    COMMENT '乐观锁版本号',
  `create_time`    datetime         DEFAULT NULL,
  `update_time`    datetime         DEFAULT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 种子行：id 由 IdTypeEnum.USER_ID=1 反推；起点由 IUserServiceImpl 的 `id > 1000` 过滤
-- 与 IM Router 的 `userId <= 1000 抛异常` 反推
INSERT INTO t_id_generate_config
  (id, remark, init_num, step, is_seq, current_start, next_threshold, id_prefix, version)
VALUES (1, '用户id', 1000, 1000, 0, 1001, 2001, NULL, 0);
```

- 步长不是硬编码，而是每行配置的 `step`；`UPDATE_RATE = 0.8f` 是代码里唯一硬编码阈值（`IdBuilderServiceImpl.java:45`）。
- `init_num`、`id_prefix` 在代码里完全没被读取（grep 无引用），是历史字段；所以 ID 是纯数字，无业务前缀。
- PO 上 `@TableName("t_id_builder_config")`（`IdBuilderPO.java:20`）与 Mapper SQL 的 `t_id_generate_config` 不一致：
  `selectById` 走注解表名、`updateIdAndVersion` 走 SQL 表名，静态看是两个表，硬伤之一（§6）。

### 2.3 内存结构

`IdBuilderServiceImpl` 的核心结构：

```java
Map<Integer, LocalSeqIdBO>    LocalSquIdMap   = new ConcurrentHashMap<>(); // 有序，:36
Map<Integer, LocalUnSeqIdBO>  LocalUnSeqIdMap = new ConcurrentHashMap<>(); // 无序，:40
Map<Integer, Semaphore>       semaphoreMap    = new ConcurrentHashMap<>(); // 每个配置一把锁，:68
float UPDATE_RATE = 0.8f;                 // 用量到 80% 触发异步续段，:45
ThreadPoolExecutor(8, 16, 60s, ArrayBlockingQueue(1000)) // 续段异步池，:56-64
```

- `LocalSeqIdBO`：`currentValue(AtomicLong)`、`currentStart`、`nextThreshold`、`step`
  （`.../service/Bo/LocalSeqIdBO.java:18-31`）；发号用 `currentValue.getAndIncrement()`（`IdBuilderServiceImpl.java:116`）。
- `LocalUnSeqIdBO`：`ConcurrentLinkedQueue<Long> idQueue`（段内打乱的无序池）+ start/threshold/step
  （`.../Bo/LocalUnSeqIdBO.java:21-34`）；`setRandomIdInQueue(begin, end)` 把 `[begin, end)` 塞进 list，
  `Collections.shuffle` 后转 `ConcurrentLinkedQueue`（:41-51）。
- **没有 `nextSegment`/双 buffer 对象**：本实现是"到 80% 异步跑一次续段，然后把 map 里的 BO 整体替换掉"。
  旧段剩余 20% 在替换瞬间丢弃（有序号段跳号）——这解释了为什么是"趋势递增"而非"连续递增"。

### 2.4 加载下一个号段的 SQL

`IdBuilderMapper`（`.../dao/mapper/IdBuilderMapper.java:21-30`）三个 UPDATE + 一个 SELECT：

```sql
-- 实际使用（:24-25）
UPDATE live_app_common.t_id_generate_config
SET next_threshold = next_threshold + step,
    current_start  = current_start + step,
    version        = version + 1
WHERE id = ? AND version = ?;

-- 未使用的两个重载（:21-22、:26-27）
UPDATE ... SET current_start = next_threshold, next_threshold = current_start + step, version = version + 1 WHERE id = #{code};
UPDATE ... SET next_threshold = #{nextThreshold}, current_start = #{currentStart}, version = version + 1 WHERE id = #{id} AND version = #{version};
```

- **不是 `SELECT ... FOR UPDATE`，而是 `UPDATE ... WHERE id=? AND version=?` 乐观锁**：
  先 `selectById` 拿 version（`IdBuilderServiceImpl.java:145`、:179），再 CAS 更新；返回 0 说明被别的实例抢了。
- 语义：UPDATE 先把 DB 的 `[current_start, next_threshold)` 推进到下一段，内存 BO 装的是更新前读到的旧段——
  DB 里是"已分配出去的下一段"，内存里是"正在用的当前段"。顺序对，但可读性差，面试易被追问。
- 失败重试：`updateRetry`（:216-273）第一次返回 0 后循环 3 次 `selectById -> updateIdAndVersion`（:246-271），
  3 次都失败 `throw new RuntimeException("更新失败")`（:272）；异常发生在异步线程被 `catch` 后吞掉（:147-148、:181-182）。
- 每行配置一个 `Semaphore(1)`（:203），`tryAcquire` 成功才提交异步任务（:138-141、:172-175），
  保证同实例对同一号段不并发续两段；失败/异常在 `finally` 释放（:149-152）。

### 2.5 两种发号流程

- 有序（`increaseSeqId`，:104-122）：取 BO（取不到打日志返回 null，:109-113）→ `refreshLocalSeqId`
  （`currentValue - currentStart > step * 0.8` 时异步续段，:132）→ `getAndIncrement()`（:116）→
  `if (num > nextThreshold) return null`（:117-120）。**边界判断在自增之后、且用 `>` 不是 `>=`**，
  号段最后一个值/下一段起点有重复放出风险。
- 无序（`increaseUnSeqId`，:79-96）：取 BO → `idQueue.poll()`（:89），取不到直接返回 null（:90-93，
  **不阻塞、不重试、不降级**）→ `refreshLocalUnSeqId`（队列剩余 `< step*0.2` 时异步续段，:164-191）。

### 2.6 并发与失败处理

- 单机：有序靠 `AtomicLong.getAndIncrement`、无序靠 `ConcurrentLinkedQueue.poll`，均无锁线程安全；
  多实例靠 DB 乐观锁+版本号抢不同段，天然不重号（前提表名一致、UPDATE 都执行成功）。
- 失败：续段失败 3 次 → 异步线程抛异常被吞 → 内存仍是旧段；有序段用完 → `num > nextThreshold` 返回 null；
  无序队列空 → 返回 null。业务侧（注册）**不判空**：`Long newUserId = idBuilderRpc.increaseUnSeqId(...)` 后
  直接 `setUserId(newUserId)`（`live-app-provide/.../IUserPhoneServiceImpl.java:73-76`），null 一路带到 `insert`。
- 没有远程兜底（Redis INCR / 雪花降级）、没有监控告警：DB 不可用或续段失败即"耗尽即不可用"。

### 2.7 重启与号段耗尽行为

- 启动：`afterPropertiesSet`（:198-205）`SelectAll` 全表（:199），对每行立即 `updateRetry` 抢一个新段（:202），
  再注册 `Semaphore`（:203）。
- 重启：上个进程没发完的号段作废（DB 已推进），ID 出现空洞；用户 id 场景可接受，订单号连续场景不可接受。
- 多实例：各实例启动/续段都抢新段，互不重叠；实例越多空洞越大。
- 号段耗尽：返回 null 而非抛异常/等待，调用方表现为"偶发注册失败"。
- 与 DB 事务关系：号段占用的 UPDATE 独立即时提交，不受业务事务影响；DB 的 `current_start/next_threshold`
  是"已分配水位"而非"已使用水位"，重启后无法恢复未使用部分。

### 2.8 用户注册在哪里调用 / ID 的格式

- 调用点：`live-app-provide/src/main/java/org/example/live/user/provider/Service/Impl/IUserPhoneServiceImpl.java:71-88`
  的 `registerAndLoginUser`：`newUserId = idBuilderRpc.increaseUnSeqId(IdTypeEnum.USER_ID.getCode())`（:73）→
  `userService.insertUser(userDTO)`（:78，写 `t_user`，`user_id` 是 `IdType.INPUT`，`UserPO.java:20-24`）→
  写 `t_user_phone`（:79-83，主键 phone）→ 删空值缓存（:85-86）→ 生成 token（:87，`Token+uuid` 存 Redis 1 天）。
- 前提：注册前 `queryByPhone`（:146-172）用 Redis `Phone{phone}` + 空值缓存防穿透；已注册用户直接登录，不调生成器。
- 格式：**纯数字 long，无业务前缀、无时间戳/机器位**（`id_prefix` 未使用）。无序号段 = 段内打乱、段间整体递增，
  对外像随机数，但可从量级推断注册规模；`IUserServiceImpl` 的 `filter(id -> id > 1000)`
  （`live-app-provide/.../IUserServiceImpl.java:97`）与 IM Router 的 `userId <= 1000` 校验
  （`ImRouterServiceImpl.java:41`）印证起始段从 1001 开始。
- 与用户服务关系：provide 只是 `@DubboReference IdBuilderRpc`（`IUserPhoneServiceImpl.java:34-35`），无本地缓存/批量；
  ID 服务是注册链路**强依赖**（Dubbo 默认 check=true，provider 不在会拖垮用户服务启动），
  一次注册 = 一次 RPC + 两次无事务 DB 写（§6）。
- 顺带：provide 自己也生成 `Token+UUID`（:95-102），但 API 登录用的是 account-provider 的 `login_token`
  （`IUserLoginServiceImpl.java:66-68`），provide 这个 token 无人消费——两套 token 并存。

## 3. 账户 / 充值（bank）

### 3.1 表结构（按 PO 还原）

| 表 | PO | 字段 |
| --- | --- | --- |
| `t_qiyu_currency_account` | `QiyuCurrencyAccountPO.java:16-26` | `user_id`(PK, INPUT)、`current_balance`、`total_charged`、`status`、`create_time`、`update_time` |
| `t_qiyu_currency_trade` | `QiyuCurrencyTradePO.java:16-27` | `id`(AUTO)、`user_id`、`num`、`type`、`status`、`create_time`、`update_time` |
| `t_pay_order` | `PayOrderPO.java:16-30` | `id`(AUTO)、`order_id`、`product_id`、`user_id`、`source`、`pay_channel`、`status`、`pay_time`、`create_time`、`update_time` |
| `t_pay_product` | `PayProductPO.java:20-33` | `id`、`name`、`price`、`extra`(JSON 含 `coin`)、`type`、`valid_status`、`create_time`、`update_time` |
| `t_pay_topic` | `PayTopicPO.java:17-27` | `id`、`topic`、`biz_code`、`status`、`remark`、`create_time`、`update_time` |

- 账户行 `user_id` 用 `IdType.INPUT`，与用户服务用户 id 同值（ID 生成器产出），跨库无外键，只能靠业务保证。
- `total_charged`、`t_qiyu_currency_trade.status`、`t_pay_order.pay_time` 在代码里**从未被写**，对账/统计字段为空。
- **账户初始化没有调用点**：`IQiyuCurrencyAccountRpc.insertOne` 只在 `QiyuCurrencyAccountRpcImpl.java:23-26`、
  `QiyuCurrencyAccountServiceImpl.java:41-47` 自实现，全仓库无业务方调用。后果：`getBalance` 返回 null →
  `consumeForSendGift` 恒定"余额不足"；`incr` 的 `decrBalanceByDb` 查不到行直接 return，充值也石沉大海。

### 3.2 支付下单

- 入口：`POST /bank/products`（商品列表 + 当前余额）、`POST /bank/payProduct`（下单），
  `live-app-api/.../controller/BankController.java:25-41`。
- `IBankServiceImpl.payProduct`（`.../Impl/IBankServiceImpl.java:57-79`）：校验参数枚举
  （`PaySourceEnum.find` / `PayChannelEnum.find`，:60-61）→ 查商品 → 组装 `PayOrderDto`（不含 price/amount）→
  `payOrderRpc.insertOne`（:70）→ `payOrderRpc.updateOrderStatus(orderId, PAYING)`（:72）→ 返回 orderId。
  真正调第三方支付是 `//todo 远程http请求 restTemplate ==>支付回调接口`（:75）。
- `PayOrderServiceImpl.insertOne`（`.../Impl/PayOrderServiceImpl.java:55-61`）：订单号 `UUID.randomUUID()`，
  插入后返回（**没用分布式 ID**，也没写金额）。
- 状态机 `WAITING_PAY(0) → PAYING(1) → PAYED(2)`，另有撤销/无效（`OrderStatusEnum.java:10-14`）；
  下单是两次 RPC 两次 DB 写，**无事务**，中间失败会留下"待支付"孤订单。
- 商品列表有 Redis 缓存（`PayProductServiceImpl.java:34-57`），详情也有（:59-76，含空值缓存）；
  商品价格/coin 数不是实时读 DB，回调校验时用 `extra`。

### 3.3 支付回调

- 入口 `POST /payNotify/wxNotify?param={json}`（`live-app-bank-api/.../Controller/PayNotifyController.java:22-25`），
  `param` 直接 `JSON.parseObject` 成 `WxPayNotifyVO{orderId,userId,bizCode}`（`IPayNotifyServiceImpl.java:22-30`、
  `WxPayNotifyVO.java:12-19`）。
- `IPayNotifyService` → Dubbo `IPayOrderRpc.payNotify`（`live-app-bank-interface/.../Rpc/IPayOrderRpc.java:43-48`）→
  `PayOrderServiceImpl.payNotify`（`.../Impl/PayOrderServiceImpl.java:82-114`）：
  1. 按 orderId 查订单，查不到返回 false（:84-88）；2. 按 bizCode 查 `t_pay_topic` 找下游 topic（:92-96）；
  3. `payNotifyHandler`（:116-128）：先 `updateOrderStatus(orderId, PAYED)`（:118），再查商品，
     若为 `QIYU_COIN(0)` 就从 `extra` 取 `coin`，`currencyAccountService.incr(userId, num)`（:120-125）；
  4. 给其它业务服务发 MQ（body = 整个 `PayOrderPO` JSON，:101-113），发送异常只打日志（:110-112），仍返回 true。
- 注意：入账用的 userId 是**回调报文里的 `payOrderDto.getUserId()`**（:124），不是订单里的 `payOrderPO.getUserId()`
  ——回调方可指定给谁加币，越权/加错人风险。
- 先改订单状态、再加币（异步），**无事务**；加币失败（线程池拒绝/账户不存在）时订单已 PAYED，用户付钱没到账，无补偿。

### 3.4 幂等与（缺失的）一致性

- 回调幂等：只判断"订单存在""topic 存在"，**不判断订单状态**。PAYED 订单再来一次回调会再次 `updateOrderStatus` +
  再次 `incr` → **重复加币**。没有 `order_id` 唯一索引、没有 `pay_notify_log` 去重表、没有状态机 CAS
  （`updateOrderStatus` 是全量 `updateById`，不是 `where status=?`）。
- 验签/金额：`WxPayNotifyVO` 只有三个字段，无签名、无金额、无时间戳校验——"知道 orderId 就能伪造回调"；
  也没有"回调金额 == 商品 price"的校验。
- 金币与礼物的关系：`t_gift_config.price` 是金币价（送礼时作为 `SendGiftMqDto.price`）；支付产品 `extra.coin`
  是充值获得金币数；`consumeForSendGift` 扣 `price` 金币、`payNotifyHandler` 加 `coin` 金币，共用
  `t_qiyu_currency_account.current_balance`，1 金币 = 1 余额单位。**没有"免费/付费金币"分账，也没有送礼收入/
  主播分成账目**。
- 流水类型 bug：充值入账也写 `TradeTypeEnum.SEND_GIFT_TRADE(0)`（`QiyuCurrencyAccountServiceImpl.java:143`），
  而枚举里明明有 `LIVING_RECHARGE(1)`（`TradeTypeEnum.java:10-11`），充值/送礼在流水里无法区分。

## 4. 用户服务（provide）与 account-provider

- 注册/登录：`live-app-api` 的 `UserLoginController`（`/userLogin/sendLoginCode`、`/userLogin/login`）→
  `IUserLoginServiceImpl`（**该类没有 `@Service`/`@Component`**，`.../Service/Impl/IUserLoginServiceImpl.java:27`）→
  `iMsgRpc.checkLoginCode` 校验验证码（:59）→ `iUserPhoneRpc.login(phone)`（:66）→ provide 的
  `IUserPhoneServiceImpl.login`（:51-64）：已注册直接返回 userId，未注册走 `registerAndLoginUser`（:71-88）→
  `iAccountTokenRpc.createAndSaveLoginToken(userId)`（:68）→ account-provider `AccountTokenServiceImpl`
  （`live-app-account-provider/.../impl/AccountTokenServiceImpl.java:23-32`）：`UUID` 作 token，
  `login_token{token} -> userId` 存 Redis 30 天 → token 写入 Cookie `live_token`（:69-83）。
- 鉴权链：Gateway `AccountCheckFilter` 从 Cookie 取 `live_token`，调 account-provider `getUserIdByToken`（Redis），
  拿到 userId 写 Header `USER_LOGIN_ID` 转发（`live-app-gateway/.../filter/AccountCheckFilter.java:59-77`）；
  API 侧 `LiveUserInfoInterceptor` 把 Header 写进 `LiveRequestContext`（ThreadLocal）
  （`live-app-framework/web-starter/.../LiveUserInfoInterceptor.java:30-37`），业务用 `getUserID()` 取。
- 注意：拦截器存进去的是 **String**（Header 原值），而 `LiveRequestContext.getUserID()` 里 `(Long) ID` 强转
  （`LiveRequestContext.java:34-40`）→ 带鉴权的请求都可能 `ClassCastException`；这是送礼/下单共用路径。
- account-provider 与 ID 生成器**没有直接关系**：token 是 UUID + Redis，不依赖分布式 ID，只消费 provide 返回的 userId。
- provide 与 ID 生成器的关系见 §2.8：注册时一次 Dubbo 取号，用户 id 是后续所有服务的关联键
  （账户 `user_id`、礼物 `user_id`、IM Router 的 `IM_BIND_IP_KEY + userId + appId` 都依赖它）。

## 5. 面试深挖点（5 条）

1. **为什么不用 UUID/雪花，而用号段？** UUID 无序、36 字符，作 InnoDB 主键导致 B+ 树随机分裂、页分裂严重且占空间；
   雪花依赖系统时钟（回拨风险）与 workerId 分配，ID 长且暴露机器信息。号段把"分配"放 DB（低频 UPDATE）、
   "发号"放内存（AtomicLong/队列，高频无锁），趋势递增、8 字节数字、对索引友好、单机可扛几十万 QPS。
   代价主动说：重启浪费未用完号段（有空洞）、强依赖 DB、多实例空洞放大。
2. **号段 vs 雪花 vs Redis INCR 怎么选？** 号段：ID 短、趋势递增、DB 依赖低、实现简单，适合用户/订单，
   缺点是有空洞、需处理续段失败；雪花：本地生成、无 DB 依赖、严格递增，但时钟回拨/workerId 复杂、19 位；
   Redis INCR：最简单、严格递增，但每号一次网络 IO、Redis 挂则不可用、不能批量摊销 RTT。
   本项目选号段与"用户 id 只要唯一、不要求连续"的诉求匹配。
3. **MQ 事务消息/本地消息表/最终一致性，这里缺什么？** 送礼是"查配置 + 发消息"的非事务操作，消息发出即返回成功，
   没有任何"业务已落库"的保证。正确做法二选一：RocketMQ 事务消息（半消息 → 执行本地事务（送礼记录落库）→
   commit/rollback，Broker 回查本地事务表）；或本地消息表（同 DB 事务写 `t_local_msg` + 业务记录，定时任务扫表重发，
   消费端幂等）。本项目两者都没有，`send` 异常还被吞，"API 成功但消息丢了"是必然存在的窗口。
4. **削峰与 RT：哪些动作该异步、哪些绝对不能？** 可异步：礼物流水、榜单/贡献值、IM 特效推送、主播收益结算、统计；
   绝不能异步：**余额校验与扣减**——资金操作必须在返回"送礼成功"前有确定结论（本地事务 + 唯一约束），
   否则就是资损。本项目 `consumeForSendGift` 在 Redis 扣减后立即返回成功、DB 异步写，把"资金确认"降级成
   "缓存确认"，是用一致性换 RT 的反面教材。合理拆分：同步 Redis Lua 原子预扣，异步 DB 落账 + 流水 + 通知，配合对账补偿。
5. **消费幂等怎么设计才经得起追问？** 首选"业务唯一键 + DB 唯一索引"：用 API 侧 uuid（或 msgId）在扣款流水表建唯一键，
   重复消费直接 `DuplicateKeyException` 返回成功；Redis 锁只能当"防并发"辅助，不能当幂等事实来源（会丢、会过期、
   重启失效）。其次要有状态机（`t_order.status` 的 CAS 更新）、重试上限、死信队列 + 告警 + 人工补偿。
   本项目只有 `SETNX gift:config:lock:{uuid}` + 5 min TTL、锁不释放、失败也 ack，一条都不满足。

## 6. 薄弱处 / 经不起追问的地方（5 条，均可指到行）

1. **消费端静态上根本不会启动，且 topic 对不上。** `SendGiftConsumer` 只是 `implements InitializingBean`，
   没有 `@Component`/`@Bean`，也没有配置类 `new` 它（grep 全仓库无引用）→ `afterPropertiesSet` 不执行；
   即使补上注解，它订阅 `live_app_im_biz_msg_topic`（`SendGiftConsumer.java:57`），生产发的却是
   `send_gift_service_topic_name`（`IGiftServiceImpl.java:67`），仍收不到。追问"消息发出去谁消费"，
   代码里没有答案。
2. **发送失败被吞 + 没有事务消息/本地消息表 → "送礼成功"不可信。** `mqProducer.send` 包在 try/catch 只打日志，
   随后 `return true`（`IGiftServiceImpl.java:70-76`）；Producer 的 retry 配置在仓库里找不到对应 yml；
   没有 half message、没有 outbox、没有补偿任务。追问"MQ 挂了用户看到什么"：接口成功、余额没扣、特效没有。
3. **幂等锁是反模式，扣款并发不设防。** 锁 key 用请求级 uuid、`setIfAbsent(..., -1, 5min)`、成功后不删除、
   拿不到锁直接 `continue` 后仍返回 `CONSUME_SUCCESS`（`SendGiftConsumer.java:61-66,92`），无 DB 唯一索引兜底；
   扣款侧 `getBalance → decr` 是 TOCTOU（`QiyuCurrencyAccountServiceImpl.java:109-117`），Redis 扣减无 Lua/原子校验，
   DB 侧 `selectById + updateById` 读改写丢更新（:124-129），线程池满时 Redis 已扣而 DB 未扣（:34-40、74-79）。
   追问"两笔并发送同一礼物、余额只剩一份会怎样"：会扣成负数。
4. **ID 生成器 4 个硬伤：`step` 不赋值、表名不一致、无缓冲切换、失败无兜底。**
   - `updateRetry` 构造 `LocalSeqIdBO/LocalUnSeqIdBO` 时从未 `setStep`（`IdBuilderServiceImpl.java:224-241`），
     而 `refreshLocalSeqId/refreshLocalUnSeqId` 第一行就是 `long step = bo.getStep()`（:130、:165）→ 自动拆箱 NPE，
     且发生在第一次发号前的刷新里；
   - `@TableName("t_id_builder_config")`（`IdBuilderPO.java:20`）与 Mapper SQL 的 `t_id_generate_config`
     （`IdBuilderMapper.java:21-30`）不是同一张表，`selectById` 与 `updateIdAndVersion` 操作不同表；
   - 没有 nextSegment/双 buffer，80% 时异步替换 BO，旧段剩余 20% 丢弃（跳号）；无序队列在刷新完成前可能被取空并
     返回 null（:89-93，不阻塞不重试）；
   - 续段失败 3 次抛 `RuntimeException`（:272），在异步线程被吞（:147-148）；号段耗尽后 `increaseSeqId` 返回 null
     （:117-120），业务侧不判空直接 insert（`IUserPhoneServiceImpl.java:73-76`）。
   追问"重启会不会重号/断号""DB 挂了呢"：不会重号，但会断号且服务不可用。
5. **支付回调/账户初始化经不起安全与幂等追问。** 回调不验签、不校验金额、不校验 userId 与订单归属，
   直接用回调里的 `userId` 加币（`PayOrderServiceImpl.java:120-125`）；无状态机幂等，PAYED 订单重复回调会重复 `incr`
   （:116-128）；账户 `insertOne` 全仓库无调用点 → 新用户没有账户，充值/送礼都静默失败；
   `PayChannelEnum.find` 返回的是 `PaySourceEnum`（`PayChannelEnum.java:22-29`），渠道校验按"支付来源"枚举判断；
   `IBankServiceImpl`、`IUserLoginServiceImpl` 还缺 `@Service`；`LiveRequestContext` 存 String 却按 Long 取
   （`LiveUserInfoInterceptor.java:36` vs `LiveRequestContext.java:34-40`）。
   追问"同一笔回调打三次会怎样""用户没账户能充值吗"：会加三次币；不能。

> 补充静态不一致（不计入上表）：`mq-starter` 的 `AutoConfiguration.imports` 包名 `org.example.mq.starter.*`
> 与实际类 `com.example.mqstarter.*` 不一致；`live-app-gift-provider` 没有 `bootstrap.yml`/`application.yml`；
> `live-app-api` 的 pom 不直接依赖 `mq-starter`（靠 `live-app-live-provider` 传递），但 `IGiftServiceImpl`
> 直接 `@Resource MQProducer`；`IBankServiceImpl` 位于 `live-app-api` 却无 `@Service`（`.../Impl/IBankServiceImpl.java:31`）。

## 附：关键文件索引

- 送礼入口：`live-app-api/src/main/java/org/example/live/user/api/controller/GiftController.java:42`
- 送礼业务：`live-app-api/src/main/java/org/example/live/user/api/Service/Impl/IGiftServiceImpl.java:53`
- 礼物配置缓存：`live-app-gift-provider/.../Service/Impl/GiftConfigServiceImpl.java:31`
- 礼物消费端：`live-app-gift-provider/.../consumer/SendGiftConsumer.java:34`
- 礼物流水（无调用）：`live-app-gift-provider/.../Rpc/GiftRecordRpcImpl.java:16`
- 余额/扣款：`live-app-bank-provider/.../service/Impl/QiyuCurrencyAccountServiceImpl.java:104`
- 支付回调：`live-app-bank-provider/.../service/Impl/PayOrderServiceImpl.java:82`
- 回调入口：`live-app-bank-api/.../Controller/PayNotifyController.java:22`
- 号段实现：`live-app-id-generate-provider/.../service/impl/IdBuilderServiceImpl.java:26`
- 号段 SQL：`live-app-id-generate-provider/.../dao/mapper/IdBuilderMapper.java:21`
- 注册取号：`live-app-provide/.../Service/Impl/IUserPhoneServiceImpl.java:71`
- 登录 token：`live-app-account-provider/.../service/impl/AccountTokenServiceImpl.java:25`
- MQ 生产者装配：`live-app-framework/mq-starter/.../producer/RocketMqProducerConfig.java:25`
