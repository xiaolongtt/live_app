# IM 路由 / IM Provider / msg-provider 代码考古笔记

> 工程：`E:\work_learn\java\live_app`（Spring Boot 3.0.4 + Spring Cloud Alibaba 2022.0.0.0-RC1 + Dubbo 3.2.0-beta.3 + Nacos + Netty + RocketMQ 4.8.0 + Redis + MySQL，多模块 Maven）
> 范围：`live-app-im-router-interface`、`live-app-im-router-provider`、`live-app-im-provider`、`live-app-msg-provider`、`live-app-msg-interface`、`live-app-common-interface`（Topic 常量），以及它们直接依赖/直接对打的类（`live-app-im-core-server-interface`、`live-app-im-core-server` 投递侧、`live-app-live-provider` 在线集合、`live-app-framework/mq-starter`）。
> 方法：**只读静态考古**（read/grep/glob），未编译、未启动。标注「推断」的内容是按代码与配置推导的，未运行验证。
> 一句话结论：**仓库里这套“Dubbo 自定义路由”不是 `Router`/`StateRouter`，而是挂在 Cluster 层的 `AbstractClusterInvoker`；消息投递不是 MQ 广播，而是「Redis 查节点 ip → Dubbo 点对点调用目标 IM 节点」。**

---

## 0. 速览：五个必须先纠正的前提

| # | 任务书里的假设 | 代码里的真相 | 证据 |
|---|---|---|---|
| 1 | 自定义 `@SPI` 路由接口 + `@Activate` | **没有自定义 @SPI 接口，也没有 @Activate**。扩展的是 Dubbo 自带的 `org.apache.dubbo.rpc.cluster.Cluster`（本身带 `@SPI`，默认 `failover`），属于**命名扩展**，靠 `cluster: imRouter` 按名引用，不走自动激活 | `live-app-im-router-provider/src/main/resources/META-INF/dubbo/internal/org.apache.dubbo.rpc.cluster.Cluster:1`、`.../cluster/ImRouterCluster.java:14` |
| 2 | 实现 Dubbo 3 的 `Router` 或 `StateRouter` | 两者都不是。实现的是 `Cluster.join()` + `AbstractClusterInvoker.doInvoke()`，在**集群容错层**重写了“选址”，顺手把路由和负载均衡一起接管 | `.../cluster/ImRouterClusterInvoker.java:17,31` |
| 3 | 从 RPC 上下文拿 `userId`/`roomId` | **只放了一个字符串 `IP`**，没有 userId、没有 roomId。userId→ip 的解析在 router-provider 的本地业务代码里做完，RpcContext 只负责把结果“捎带”给 ClusterInvoker | `.../server/Impl/ImRouterServiceImpl.java:45,50`、`.../cluster/ImRouterClusterInvoker.java:33` |
| 4 | 过滤后为空走兜底/广播 | **没有任何兜底**：直接 `throw new RpcException("没有找到对应的服务器")`，不广播、不返回全量、不 failover 重试 | `.../cluster/ImRouterClusterInvoker.java:46-48` |
| 5 | IM Provider 负责把消息投到 IM 节点 | **im-provider 完全不投消息**，它只做“token 发放 + 在线判断”；真正的投递在 **im-router-provider**（Dubbo 点对点调用 im-core-server 的 `ImRouterHandlerRpc`） | `live-app-im-provider/src/main/java/com/example/liveappimprovider/...`（全模块仅 4 个类）、`.../server/Impl/ImRouterServiceImpl.java:51` |

另外两个“一句话就会翻车”的点：

- `live-app-im-router-provider/src/main/resources/bootstrap.yaml:3` 的值是 `imRouter``` （带两个反引号），且该模块 pom 没有 `spring-cloud-starter-bootstrap`（对比 `live-app-msg-provider/pom.xml:40-44` 有）→ **这份配置要么没被加载，要么按名找不到扩展**。也就是说：默认启动下 IP 路由实际不生效，退化为默认 `failover` 随机选址（推断，未运行验证）。
- `im:bind:ip:` 的 key 拼接方向在三个地方不一致：写是 `userId+appId`，删有一处是 `appId+userId`，`ImOnlineRpc.isOnline` 读的是 `appId+userId`（见 §2.2、§7）。

---

## 1. Dubbo “自定义路由”的完整实现

### 1.1 扩展点：为什么是 Cluster 而不是 Router

Dubbo 的选址链路大致是：

```
Consumer 调用
  → Cluster$join(Directory)            ← 集群容错策略（failover/forking/broadcast…）
  → AbstractClusterInvoker.invoke()
      → list(invocation)               ← Directory.list()：注册中心 + 路由链（Router/StateRouter）筛出候选
      → select(...)                    ← LoadBalance 选一个
      → doInvoke(...)                  ← 真正调用，failover 在这里做 retry
```

本仓库没有从“路由链”下手，而是**替换了整个 Cluster**，在 `doInvoke` 里自己完成“选址 + 调用”：

- 扩展名登记：`live-app-im-router-provider/src/main/resources/META-INF/dubbo/internal/org.apache.dubbo.rpc.cluster.Cluster:1`
  `imRouter=com.example.liveappimrouterprovider.cluster.ImRouterCluster`
- 注册目录用的是 `META-INF/dubbo/internal/`——Dubbo 本意是放内置实现，业务扩展规范位置是 `META-INF/dubbo/`；放 internal 一样能被 `ExtensionLoader` 的命名扩展加载到，属于“能用但越界”。
- `ImRouterCluster implements Cluster`（`live-app-im-router-provider/.../cluster/ImRouterCluster.java:14`），`join(Directory<T>, boolean buildFilterChain)`（`:16`）里返回自定义 Invoker；这里**直接 new，没有 buildFilterChain**，意味着默认的 Filter 链（含 Monitor、Exception 处理等）在 `join` 阶段被跳过（Dubbo 3.2 的 `Cluster.join` 第二参数就是给实现方决定是否包装 filter chain 用的）。

### 1.2 SPI 机制与 @Activate 的真实关系（要能背下来）

- `Cluster` 是 Dubbo 的内置 SPI 接口，注解是 `@SPI(Cluster.DEFAULT)`，`DEFAULT = "failover"`。SPI 文件里的 `key=实现类` 就是**命名扩展**，通过 `ExtensionLoader.getExtensionLoader(Cluster.class).getExtension("imRouter")` 按名取。
- `@Activate` 只作用于“自动激活”型扩展（Filter、Protocol、InvokerListener 等），用 `group`/`order` 决定在哪些场景、以什么顺序被自动织入。**Cluster 不是自动激活型扩展**，所以本仓库找不到 `@Activate` 是正常的，不是漏写。
- 因此“@Activate 条件”这一问在本项目的正确答案是：**没有 @Activate；生效条件 = 配置里显式写了 `cluster=imRouter`**。
- 配置里写错名字的后果：`ExtensionLoader` 抛 `IllegalStateException: No such extension ... by name`，Dubbo 启动/首次调用即失败（这也是 §0 说 `imRouter``` 危险的原因）。

### 1.3 `ImRouterClusterInvoker.doInvoke` 逐行考古

`live-app-im-router-provider/src/main/java/com/example/liveappimrouterprovider/cluster/ImRouterClusterInvoker.java:31-50`：

| 行 | 代码 | 说明 |
|---|---|---|
| 32 | `checkWhetherDestroyed()` | 标准的生命周期检查 |
| 33 | `String ip = (String) RpcContext.getContext().get("IP")` | 唯一的“路由参数”入口；取不到直接抛异常，**没有默认值、没有降级** |
| 34-36 | 空则 `throw new RpcException("IP地址不能为空")` | 说明调用方必须先 set，否则必挂 |
| 39 | `List<Invoker<T>> invokers = list(invocation)` | 来自 `Directory.list()`，即注册中心（Nacos）上的全量 provider + 已生效的路由链结果；**没有过滤 `isAvailable()`** |
| 41-45 | `invoker.getUrl().getHost()+":"+getPort()` 与 `ip` 全等匹配，`findFirst()` | 字符串全等，大小写/端口/多网卡都不做归一化；同一 ip:port 理论上只应有一个 Invoker |
| 46-48 | 匹配不到 → `throw new RpcException("没有找到对应的服务器")` | **兜底策略 = 快速失败**；`RpcException` 未指定 code，属 `UNKNOWN_EXCEPTION`，上层感知不到“无节点”语义 |
| 49 | `matchInvoker.invoke(invocation)` | 直接 invoke，**绕过了 `select()` / `LoadBalance`** |

由此推出三条硬结论：

1. **负载均衡彻底失效**（本来 ip:port 已唯一，但这解释了为什么 `loadbalance` 配置对本链路无效）；
2. **重试彻底失效**：`retries` 是在 `failover` 的 `doInvoke` 内部对 `select/reselect` 循环实现的，这里直接 invoke，连接失败即抛出；
3. **可用性检查失效**：`list()` 不做 `available` 过滤，可能选中刚下线但还没从目录摘除的节点。

### 1.4 参数是怎么进 RpcContext 的（谁 set、set 了什么）

`live-app-im-router-provider/src/main/java/com/example/liveappimrouterprovider/server/Impl/ImRouterServiceImpl.java`：

```java
// 38-52  sendMsg
userId/appId 参数校验 → redis get(IM_BIND_IP_KEY + userId + appId)   // :41-45
if (serverIp == null) throw IllegalArgumentException               // :46-48
RpcContext.getContext().set("IP", serverIp);                       // :50
imRouterHandlerRpc.routerMsg(msg);                                 // :51
```

- 只有 `IP` 一个键，值是 `ip:port` 字符串；**userId/roomId 不参与路由**。
- `RpcContext` 是 ThreadLocal，同步调用下 ClusterInvoker 与 set 在同一线程，所以能读到；换 async / 业务线程池 / `CompletableFuture` 就会丢（这也是“为什么必须在每次调用前重新 set”的答案）。
- `batchSendMsg`（`:60-89`）在**循环体内**重新 `set("IP", ip)`（`:80`）再调用，逻辑上正确；如果 Dubbo 在调用结束后清理 attachment，这里的写法刚好躲过一劫。若把 set 提到循环外就是隐性 bug。

### 1.5 “用户在线绑定关系”存在哪、怎么查

- **存储：Redis 单 key**，不是 Dubbo 元数据、不是 Nacos。
  `ImCoreServerConstants.IM_BIND_IP_KEY = "im:bind:ip:"`（`live-app-im-core-server-interface/.../constants/ImCoreServerConstants.java:15`）
  实际 key 形如 `im:bind:ip:{userId}{appId}`（**没有分隔符**）。
- **谁写**：IM 节点 Netty 登录成功时
  `live-app-im-core-server/.../handler/Impl/ImLoginMsgHandlerImpl.java:132-134`
  value = `ChannelHandlerContextCache.getServerIpAddress()`，TTL = `DEFAULT_HEART_BEAT_TIME*2` = 60s。
- 这个 value 从哪来：启动参数环境变量拼出来的
  `live-app-im-core-server/.../stater/TcpImCoreServerStater.java:64-70`（`DUBBO_IP_TO_REGISTRY + ":" + DUBBO_PORT_TO_REGISTRY`，为空则直接启动失败）；WS 启动器同样逻辑 `.../stater/WsImCoreServerStater.java:78-83`。
  **关键设计含义**：Redis 里存的 ip:port 必须与 Dubbo 注册到 Nacos 的 provider 地址一致，否则 §1.3 的字符串全等匹配永远匹配不到。这里借用了 `DUBBO_IP_TO_REGISTRY/DUBBO_PORT_TO_REGISTRY` 让二者天然一致——这也是这套方案最“巧”也最脆的地方（Netty 监听端口与 Dubbo 端口是两回事，注释里把二者混为一谈）。
- **续期**：心跳时 `expire(..., 5, MINUTES)`（`.../handler/Impl/ImHeartBeatMsgHandlerImpl.java:57`）→ TTL 从 60s 变 5min，与登录时写入的 TTL 不一致。
- **谁删**：登出 `.../handler/Impl/ImLogoutMsgHandlerImpl.java:60`（`userId+appId`）、连接断开 `.../handler/Tcp/TcpImCoreServerHandler.java:47`（`appId+userId`）。三处两个方向，见 §7。
- **怎么查**：router-provider 直接 `StringRedisTemplate.opsForValue().get(key)`（`.../ImRouterServiceImpl.java:45`），**每次发送查一次，无本地缓存、无批量 mget**。

### 1.6 过滤 + 兜底的真实行为（面试必须讲清）

| 场景 | 当前行为 | 后果 |
|---|---|---|
| 用户没绑定（离线/未登录） | `sendMsg` 抛 `IllegalArgumentException`；`batchSendMsg` **静默跳过该 userId**（`:67-75` 里 `serverIp` 为空则不放进分组） | 点对点：调用方收到异常；群播：静默丢，调用方不知道谁没收到 |
| 绑定存在但 Invoker 列表里没有该 ip:port | `doInvoke` 抛 `RpcException("没有找到对应的服务器")` | 立即失败。常见于节点刚重启、注册中心还没推送/还没摘除的窗口 |
| 匹配到 Invoker 但目标节点上该用户 channel 已不在 | `ImRouterHandlerServerImpl.sendMsgToClient` 返回 false（`live-app-im-core-server/.../Server/Impl/ImRouterHandlerServerImpl.java:43-50`） | **静默丢消息**，且不记录 ack、不发延迟重试（`:33-37` 只有发送成功才 `recordMsgAck`） |
| 多节点同一个用户（多端登录） | `ChannelHandlerContextCache` 只以 userId 为 key（`.../common/ChannelHandlerContextCache.java:32`），没有 appId/device 维度 | 后登录取代前登录，Redis 只留一个 ip → 消息只落到一台 |

**没有任何兜底分支**：不返回全量 invoker、不广播、不排队、不落库补偿。

### 1.7 生效范围：全局 consumer 级，不是 service tag

- 配置位置只有 `live-app-im-router-provider/src/main/resources/bootstrap.yaml:1-3`：
  ```yaml
  dubbo:
    consumer:
      cluster: imRouter``
  ```
- `dubbo.consumer.cluster` 是**消费者应用级全局配置**，会作用到该应用内**所有** `@DubboReference`。目前该模块只有 `ImRouterHandlerRpc` 一个引用（`.../ImRouterServiceImpl.java:31-32`），所以侥幸没炸；将来再加一个普通 reference，它会因为没有 `IP` 直接 `throw new RpcException("IP地址不能为空")`。
- 没有使用 `@DubboReference(parameters = {"router", "..."})`、没有 `@DubboReference(cluster="imRouter")` 的单引用覆盖、没有 `tag`/`service-discovery` 相关配置。
- 增量风险（§0 已提）：模块 pom（`live-app-im-router-provider/pom.xml:12-34`）无 `spring-cloud-starter-bootstrap`，Spring Boot 3 默认不加载 `bootstrap.*`；即便加载也读成带反引号的字符串。**结论：这份 cluster 配置在默认启动路径下基本等于不存在。**

### 1.8 失败/缓存机制

| 问题 | 答案 |
|---|---|
| 每次调用都查 Redis 吗 | 是。`sendMsg` 一次 get，`batchSendMsg` 每个 userId 一次 get（N 次 RTT，无 pipeline/mget） |
| 有本地缓存吗 | 没有。Caffeine/Guava/`@Cacheable` 全无 |
| Invoker 列表有缓存吗 | 有，但是 Dubbo 自带的 `RegistryDirectory`（注册中心推送式刷新），不是业务缓存；业务代码每次 `list(invocation)` 取当前快照 |
| 失败了会重试吗 | 不会（§1.3 结论 2） |
| 有没有降级到 failover | 没有，代码里没有 `super.doInvoke`、没有 `select()` |
| 有没有“无节点时抛 RpcException 的专用 code” | 没有，用的是默认 `UNKNOWN_EXCEPTION` |

### 1.9 如果要用“正统 Dubbo 路由”该怎么做（加分项）

| 方案 | 做法 | 代价 |
|---|---|---|
| 标签路由 / TagRouter | 给每个 IM 节点 provider 配 `tag=ip:port`，消费端 `RpcContext.getServerContext().setAttachment("tag", ip + ":" + port)`（Dubbo 3 也可用 `dubbo.consumer.tag` / `application.tag`） | 需要 Dubbo 3.x 标签路由语义支持，URL 参数随版本有差异（3.2.0-beta.3 需按源码确认 `router`/`tag` 参数是否仍生效） |
| 服务发现 + 直连 | `@DubboReference(url = "dubbo://ip:port")` 动态建引用，或用 Dubbo 3 的 `DubboReferenceBuilder` 运行时建 | 引用对象要缓存/销毁，连接数随节点数膨胀 |
| 自定义 `Router`（`route(List<Invoker>, URL, Invocation)`）/ `StateRouter`（`route(StateRouterContext, URL)`） | 注册到 `RouterFactory`/`StateRouterFactory`，从 `invocation.getAttachment("im_ip")` 取参数，返回过滤后的 invoker 列表；为空时返回 `Collections.emptyList()`，让上层的 `No provider available` 统一处理 | 需要理解路由链优先级（`Prioritized`）、缓存（StateRouter 按 `StateRouterContext` 缓存，必须自己保证“地址变了要失效”），比 Cluster 方案复杂但**不破坏 LB/重试/可用性检查** |
| 官方 `broadcast` 集群 | 不用路由：`cluster=broadcast` 把调用打到所有 IM 节点，由节点本地判断 `ChannelHandlerContextCache` 有没有 channel | 节点数 × 每消息一次 RPC，正是任务书里说的“消息风暴”来源；本项目显然是为了避免这个才做了 ip 路由 |

---

## 2. IM Provider 的角色

### 2.1 它暴露什么、不做什么

`live-app-im-provider` 全模块只有 4 个业务类，职责极其收窄：

| Dubbo 接口 | 实现 | 方法 | 实际作用 |
|---|---|---|---|
| `ImTokenRpc`（`live-app-im-interface/.../Rpc/ImTokenRpc.java:9`） | `ImTokenRpcImpl:14` | `createTmLoginToken(long userId, int appid)` / `getUserIdByToken(String token)` | IM 连接鉴权的 token 发放/校验 |
| `ImOnlineRpc`（`live-app-im-interface/.../Rpc/ImOnlineRpc.java:9`） | `ImOnlineRpcIml:14` | `isOnline(long userId, int appId)` | 判断某用户是否在线（给业务方“要不要发 IM/要不要走离线”用） |

实现细节：

- token 生成：`UUID.randomUUID() + "%" + appid`，`Redis SET token → userId, TTL 5min`（`live-app-im-provider/.../server/Impl/ImTokenServerImpl.java:25-26`）。取回时强转 `(Long)`（`:36`）——依赖 `RedisTemplate` 的序列化器把数字反序列化成 `Long`，一旦序列化器换成 Jackson 泛型就可能变成 `Integer` 而 `ClassCastException`（属于脆弱点）。
- 在线判断：`redisTemplate.hasKey(IM_BIND_IP_KEY + appId + userId)`（`.../server/Impl/ImOnlineServerImpl.java:30`）。
  **与写入方方向相反**：写入是 `userId+appId`（`ImLoginMsgHandlerImpl.java:132`），读取是 `appId+userId` → 除非 userId 和 appId 恰好拼出同样字符串，`isOnline` 恒为 `false`。这是可直接指出的正确性 bug。
- 该模块**没有任何 `src/main/resources`**（无 bootstrap/application 配置），`LiveAppImProviderApplication` 只有 `@SpringBootApplication` + `@EnableDubbo`（`:7-8`）→ Dubbo 的 `registry/protocol` 全靠外部注入或默认值（推断）。

### 2.2 消息投递到底发生在哪

**不在 im-provider，在 im-router-provider**。链路是纯 Dubbo 点对点，不是 MQ 广播：

```
业务方（gift-provider / msg-provider）
   └─ @DubboReference ImRouterRpc.sendMsg(ImMsgBodyDto)      // live-app-im-router-interface:18
        └─ ImRouterRpcImpl (@DubboService)                   // im-router-provider/.../Rpc/ImRouterRpcImpl.java:17
             └─ ImRouterServiceImpl.sendMsg                    // :38
                  ├─ Redis GET im:bind:ip:{userId}{appId}     // :45  ← 用户在线绑定关系
                  ├─ RpcContext.set("IP", ip)                 // :50
                  └─ @DubboReference ImRouterHandlerRpc.routerMsg(msg)  // :51
                       └─ [Cluster=imRouter] 按 ip:port 选中唯一 IM 节点
                            └─ ImRouterHandlerRpcImpl (@DubboService)   // im-core-server/.../Rpc/ImRouterHandlerRpcImpl.java:17
                                 └─ ImRouterHandlerServer.onReceive
                                      └─ ChannelHandlerContextCache.get(userId) → channel.writeAndFlush  // :43-49
```

要点：

- **没有 Dubbo 泛化调用**（`GenericService`/`$invoke` 全仓 0 处），是强类型接口 + 接口 jar（`live-app-im-router-interface`、`live-app-im-core-server-interface`）共享。
- **RocketMQ 不参与“投递到 IM 节点”**，它只用在两个方向：① 上行：Netty 收到客户端业务包 → 发 `live_app_im_biz_msg_topic`（`.../handler/Impl/ImSimpleMsgHandlerImpl.java:40-47`）；② 状态：登录/登出发 `im_online_topic`/`im_offline_topic`（`ImLoginMsgHandlerImpl.java:98`、`ImLogoutMsgHandlerImpl.java:94`）；③ 可靠性：ack 延迟消息走 `live_app_im_ack_msg_topic`（`IMsgAckCheckServiceImpl.java:50-52`，delayLevel=2 即 5s）。
- 所以“减少无效广播”的实现方式是：**先精准算出“每个目标用户在哪个节点”，再把同一节点的消息合并成一次 RPC**，而不是“广播给所有节点让节点本地判断”。

### 2.3 Topic / Tag 常量与消息体结构

Topic 常量集中在 `live-app-common-interface/src/main/java/org/example/live/common/interfaces/Topic/`：

| 常量 | 值 | 行 | 生产方 | 消费方 |
|---|---|---|---|---|
| `LIVE_APP_IM_BIZ_MSG_TOPIC` | `live_app_im_biz_msg_topic` | `ImCoreServerProviderTopicNames.java:13` | im-core-server `ImSimpleMsgHandlerImpl:42` | msg-provider `ImMsgConsumer:45`、gift-provider `SendGiftConsumer:57`（**同一个 topic 被两个业务各订阅一份，无 tag 区分**） |
| `LIVE_APP_IM_ACK_MSG_TOPIC` | `live_app_im_ack_msg_topic` | `:18` | im-core-server `IMsgAckCheckServiceImpl:50` | im-core-server `ImAckConsumer:45` |
| `IM_ONLINE_TOPIC` | `im_online_topic` | `:23` | im-core-server `ImLoginMsgHandlerImpl:98` | live-provider `LivingRoomOnlineConsumer:40` |
| `IM_OFFLINE_TOPIC` | `im_offline_topic` | `:28` | im-core-server `ImLogoutMsgHandlerImpl:94` | live-provider `LivingRoomOfflineConsumer:40` |
| `SEND_GIFT_SERVICE_TOPIC_NAME` | `send_gift_service_topic_name` | `sendGiftServiceTopicName.java:10` | live-app-api `IGiftServiceImpl:67` | gift-provider `SendGiftConsumer:57`（**注意：它订阅的是 biz_msg_topic，不是这个**，见 §7） |

- **所有消费者都用 `subscribe(topic, " ")`**（tag = 一个空格），而所有生产方都不设置 tag（`Message` 只设 topic/body）。tag 语义高度依赖 `FilterAPI` 对空白串的处理，属于可被追问的写法；正确写法是 `"*"`。
- 消息体结构（`live-app-im-interface/.../dto/ImMsgBodyDto.java:15-41`，`Serializable`，Fastjson 序列化）：

| 字段 | 类型 | 含义 |
|---|---|---|
| `msgId` | String | 消息唯一 id，仅用于 ack；**由目标节点发送前才生成**（`ImRouterHandlerServerImpl.java:45` `UUID.randomUUID()`），所以 router 侧传入时是 null |
| `appId` | int | 业务线 id，`AppIdEnum.LIVE_BIZ = 10001`（`.../constants/AppIdEnum.java:10`） |
| `userId` | Long | 目标用户 |
| `token` | String | 仅登录/心跳包用；下行消息不使用 |
| `bizCode` | int | 业务码，见 `ImMsgBizCodeEnum`：5555 聊天 / 5556 送礼成功 / 5557 送礼失败 / 5558 PK 送礼 / 5559 PK 连线（`live-app-im-core-server-interface/.../constants/ImMsgBizCodeEnum.java:11-15`） |
| `data` | String | 业务载荷（二次 JSON），如 `MessageDTO` / `{"url": ...}` |

- `batchSendMsg` 的入参是 `List<ImMsgBodyDto>`，语义是“同一条群播消息展开成 N 个收件人副本”，内部再按 ip 分组（见 §3.4）。

---

## 3. msg-provider：名字叫 msg，干的是短信

### 3.1 它到底是谁

| 事实 | 证据 |
|---|---|
| 对外只暴露 `IMsgRpc`（发短信验证码 / 校验验证码 / 落库） | `live-app-msg-interface/.../interfaces/IMsgRpc.java:12`；实现 `live-app-msg-provider/.../Rpc/MsgRpcImpl.java:16-17` |
| 是短信验证码服务：6 位码、60s 有效、60s 内不可重发、异步线程池落库 | `.../Service/impl/IMsgRpcServiceImpl.java:29,44-52,54-58,83-88` |
| 顺带兼任 **IM 聊天消息的“群播编排器”**（消费 biz topic → 查房间在线用户 → 调 router 批量下发） | `.../Consumer/handler/Impl/MessageHandlerImpl.java:34-58` |
| 启动方式：`WebApplicationType.NONE` + `@EnableDiscoveryClient` + `@EnableDubbo` | `.../MsgProviderApplication.java:15-22` |

### 3.2 实体与表结构

- 只有一个 PO：`SmsPO` → 表 `t_sms`（`.../Dao/po/SmsPO.java:18-30`），字段 `id`(自增)/`code`(Integer)/`phone`/`sendTime`/`updateTime`；Mapper 是 MyBatis-Plus 的 `BaseMapper`（`.../Dao/mapper/MsgMapper.java:14`），无自定义 SQL。
- **仓库里没有 `t_sms` 的建表脚本**（全仓 `*.sql` 只有 `expand/yu-like/sql/create_table.sql` 里 user/blog/thumb 三张表），也没找到 `live-app` 库的 DDL。
- **没有任何 IM 消息表**：无 `im_msg`、无会话表、无离线消息表、无未读表。

### 3.3 会话 / 未读 / 存储 / 历史拉取

| 能力 | 有没有 | 说明 |
|---|---|---|
| 会话（conversation） | ❌ | 只有“房间在线用户集合”这种弱关系，见 §3.4 |
| 未读计数 | ❌ | 全仓 grep `unread` 无命中；无相关 Redis key |
| 消息持久化 | ❌ | `t_sms` 存的是验证码，不是聊天消息；`ImMsgBodyDto` 下行后不落库 |
| 历史消息拉取 | ❌ | 无 `IMsgRpc` 历史接口、无分页查询、无游标 key |
| 消息去重/幂等 | ❌ | `msgId` 由目标节点生成（每个节点各自 UUID），跨节点无法去重；`SendGiftConsumer` 用 Redis `setIfAbsent` 做的锁是“礼物 uuid 维度”的（`live-app-gift-provider/.../SendGiftConsumer.java:62`），不是消息维度 |
| ack 可靠性 | ⚠️ 半成品 | 目标节点发完记 `im:msg:ack:{userId%100}:{appId}` hash + 发 5s 延迟消息，收到客户端 ack 才删；最多补发 1 次（`ImAckConsumer.java:53-59`）。**该消费者未注册为 Bean**，见 §7 |

> 结论：这个项目**没有 IM 消息存储**，是纯内存（Netty channel）+ 实时转发模型；离线消息依赖 `im:bind:ip:` 不存在时由调用方自行处理。

### 3.4 消费者 / 生产者与“群播降噪”的真实实现

`MessageHandlerImpl.handleMsg`（`.../Consumer/handler/Impl/MessageHandlerImpl.java:34-58`）：

```
bizCode == 5555 ?
  data → MessageDTO（含 roomId / content / sender）
  → ILivingRoomRpc.queryUserIdsByRoomId(roomId, appId)   // :46  ← 直播间在线用户集合
  → 对每个 userId 复制一份 ImMsgBodyDto（data 重复 JSON 序列化 N 次）  // :49-56
  → imRouterRpc.batchSendMsg(list)                        // :57
```

而在 router 侧（`ImRouterServiceImpl.batchSendMsg:60-89`）：

```
userIds.forEach → Redis GET im:bind:ip:{userId}{appId}   // :67  逐条 GET，无 mget
   → Map<ip, List<userId>>                                // :65,69-75
for ip in map:
   RpcContext.set("IP", ip)                               // :80
   过滤出这群 userId 的 msgToSend（msgList.stream().filter(userIdsToSend.contains)）  // :83
   → 1 次 Dubbo RPC 到该节点                              // :84
```

“减少无效广播/消息风暴”的真实机制因此是三层归约：**① 只发给房间里的人（Redis Set，`live-app-live-provider/.../Service/impl/livingRoomServiceImpl.java:174-183` 用 `SCAN` 拉全量成员）；② 只发给“确实在线绑定”的人（`im:bind:ip:` 不存在就跳过）；③ 把同一节点的收件人合并成一次 RPC（而不是 N 次或广播）**。

但代价也很直白（`batchSendMsg`）：

- 复杂度 `O(ips × n × m)`：`msgToSend` 的过滤对每个 ip 又把 msgList 全扫一遍，且 `List.contains` 是 O(m)；N 大时是明显热点。
- 每用户一次 Redis RTT，没有 `MGET`/pipeline。
- `msgList.get(0).getAppId()`（`:62`）假定整批 appId 相同，混批会错。
- 群播消息的 `msgId`、`token` 全为 null，接收侧 ack 能力在群播场景其实失效（msgId 由节点补）。

### 3.5 生产者

msg-provider 自己不产 MQ 消息（只消费 biz topic）；它是 Dubbo 生产者的角色：`@DubboService MsgRpcImpl` + `@DubboReference ImRouterRpc / ILivingRoomRpc`（`MessageHandlerImpl.java:27-31`）。

---

## 4. 配置考古：真实值（本地文件，未含 Nacos 远端）

| 模块 | 配置文件 | 真实内容 |
|---|---|---|
| 根 pom | `pom.xml:43,48` | `dubbo.version=3.2.0-beta.3`、`springboot.version=3.0.4`；Spring Cloud Alibaba `2022.0.0.0-RC1`（`:62-67`）；**msg-provider/msg-interface 在 `<modules>` 里重复声明**（`:15-18`） |
| 端点参考：live-app-provide | `live-app-provide/src/main/resources/application.yml:20-27` | `application.name=live-user-provide`；`registry.address=nacos://127.0.0.1:8848?namespace=qiyu-live-test&&username=qiyu&&password=qiyu`；`protocol.name=dubbo / port=9090`；**无 timeout/retries** |
| 端点参考：id-generate-provider | `live-app-id-generate-provider/src/main/resources/application.yml:8-15` | **application.name 也叫 `live-user-provide`**（复制粘贴，服务名冲突）；registry 同上；port `9098` |
| live-app-api | `live-app-api/src/main/resources/dubbo.properties:1-2` | `dubbo.application.name=live-api-application`；registry 同上 |
| live-app-provide 的 dubbo.properties | `live-app-provide/src/main/resources/dubbo.properties:1-5` | **全部被注释掉**（死文件） |
| **im-router-provider** | `live-app-im-router-provider/src/main/resources/bootstrap.yaml:1-3` | 只有 `dubbo.consumer.cluster: imRouter```；**无 application.name / registry / protocol / timeout / retries** |
| **msg-provider** | `live-app-msg-provider/src/main/resources/bootstrap.yml:1-13` | `spring.application.name=live-user-provider`（**又撞名**）、`spring.cloud.nacos.username/password=qiyu`、`discovery.server-addr=127.0.0.1:8848`、`namespace=qiyu-live-test`；**无 dubbo.\*、无 rocketmq.\*** |
| **im-provider** | 无 resources 目录 | 全默认（推断需要外部 `-D` 注入） |
| **im-core-server** | 无 resources 目录 | 强依赖启动参数：`qiyu.im.ws.port`（`@Value`，缺失直接启动失败）、`DUBBO_IP_TO_REGISTRY`/`DUBBO_PORT_TO_REGISTRY`（`TcpImCoreServerStater.java:64-68`） |
| **msg-provider Dubbo 版本** | `live-app-msg-provider/pom.xml:15,27-31` | 子模块 `<properties>` 覆写 `dubbo.version=2.7.8`，而其它模块用根 pom 的 `3.2.0-beta.3` → **同一工程混用 Dubbo 2.7.8 与 3.2.0-beta.3 客户端** |
| RocketMQ | 无任何 yml/properties | `rocketmq.consumer.name-srv / group-name`、`rocketmq.producer.*` 从未在仓库配置；`RocketMQConsumerProperties` 是 `@ConfigurationProperties("rocketmq.consumer")`（`live-app-framework/mq-starter/.../RocketMQConsumerProperties.java:13-18`） |

Nacos 配置中心用法（重点）：

- `spring-cloud-starter-alibaba-nacos-config` 只出现在 msg-provider（`pom.xml:36-39`）和 gift-provider 的依赖里；**没有任何模块写 `spring.cloud.nacos.config.*`，也没有 Spring Boot 3 必需的 `spring.config.import=nacos:...`**。
- msg-provider 的 `bootstrap.yml` 只有 `discovery` 段 → **配置中心实际未启用**，Dubbo/Redis/RocketMQ 的配置全部来自本地文件或外部注入。所谓“用 Nacos 当配置中心”在本快照里停留在“依赖已引入”阶段。
- 命名空间/账号密码硬编码在代码里（`namespace=qiyu-live-test`、`username=qiyu`、`password=qiyu`），是典型教学工程做法。

---

## 5. 端到端时序（代码事实版）

```
发送方 A 在直播间打字
 1. A --TCP/WS--> IM 节点 N1：ImMsg(code=1003)            [TcpImCoreServerHandler:28-34 / WsImCoreServerHandler]
 2. N1 校验 userId/appId 来自 channel attr：ImContextUtils.getUserId
 3. N1 --MQ--> live_app_im_biz_msg_topic（body 原样转发） [ImSimpleMsgHandlerImpl:40-47]
 4. msg-provider 消费（设计上；实际未注册 Bean）          [ImMsgConsumer:45-52]
    4.1 bizCode=5555 → 取 MessageDTO.roomId
    4.2 Dubbo → live-provider：Redis SCAN 房间在线 userIds [livingRoomServiceImpl:174-183]
    4.3 每个 userId 复制一份 ImMsgBodyDto                 [MessageHandlerImpl:49-56]
    4.4 Dubbo → im-router：batchSendMsg
 5. router：userId → Redis im:bind:ip:{userId}{appId} → Map<ip, userIds>
 6. router：RpcContext.set("IP", ip) → Dubbo 调 ImRouterHandlerRpc
    （Cluster=imRouter：list(invokers) → host:port 全等匹配 → 直接 invoke）
 7. 目标节点 N2：ChannelHandlerContextCache.get(userId) → channel.writeAndFlush(ImMsg 1003)
    7.1 成功：msgId=UUID → Redis hash im:msg:ack:{userId%100}:{appId} → 5s 延迟消息
    7.2 客户端回 ack=1005 → ack topic → 收到则删 hash，未收到最多补发 1 次
```

---

## 6. 面试深挖点（5 条）

1. **Dubbo 路由 vs 集群容错：你抄的是哪一层？**
   标准链路是 `Directory.list()` 里跑 Router/StateRouter 得到候选集 → `LoadBalance.select()` 选一个 → `Cluster.doInvoke` 做容错（failover 重试）。本项目**跳过前两步**，在 Cluster 层自己做了“路由 + 选址”，直接 `invoke`。收益是实现简单、解析一次 ip 就够；代价是**丢掉了负载均衡、重试、可用性检查、以及 Router 的缓存/优先级别机制**。要能说出“正确做法是自定义 Router/StateRouter 或 TagRouter，让 Cluster 保持 failover”。
2. **SPI 加载机制：为什么把文件放 `META-INF/dubbo/internal/` 也能生效？**
   `ExtensionLoader.loadDirectory` 会扫 `META-INF/dubbo/internal/`、`META-INF/dubbo/`、`META-INF/services/` 三处，`key=value` 即命名扩展；`@SPI` 只声明接口是 SPI 及其默认扩展名（`Cluster` 默认 `failover`）。`@Activate` 是给 Filter/Protocol 这类“自动织入”扩展用的，Cluster 不走它，**所以本项目没有 @Activate 是正确的，不是遗漏**。
3. **“减少无效广播/消息风暴”到底怎么实现？**
   三层归约：房间在线集合（Redis Set，避免全站广播）→ 节点绑定（`im:bind:ip:`，避免发给离线用户）→ 按 ip 合并批量 RPC（避免 N 次调用/广播）。反面对照是 `cluster=broadcast`：每条消息打到所有 IM 节点、由节点本地 `ChannelHandlerContextCache` 判断有无 channel，节点数 × 消息量就是风暴来源。
4. **RpcContext 传参的边界**：ThreadLocal、同步调用同线程才安全；异步/线程池/`CompletableFuture` 会丢；调用结束后 attachment 可能被清理，所以必须在每次 RPC 前 set。更进一步：这种“参数只在本机 Cluster 用”的写法不需要跨进程传递，本质是**本地线程上下文**，不是协议头。
5. **在线状态的一致性**：`im:bind:ip:` TTL 60s/5min 两套、靠心跳续期，写删方向还不一致；Netty channel 在进程内、绑定关系在 Redis，两者是**最终一致**，所以必然存在“Redis 说在线、节点说没 channel”的窗口。引出下一问：怎么保证不丢？答：ack + 延迟重投（本项目做了半套），或落库离线消息（本项目没做）。

---

## 7. 薄弱处 / 经不起追问的地方（5 条，都能被一行代码问倒）

1. **`bootstrap.yaml` 既可能没被加载，值又是坏的。**
   `live-app-im-router-provider/src/main/resources/bootstrap.yaml:3` 写的是 `cluster: imRouter``` ，YAML 里反引号不是转义符，plain scalar 会连两个反引号一起变成 `imRouter`` → `ExtensionLoader` 按名找不到扩展。加上该模块 pom 没有 `spring-cloud-starter-bootstrap`（对比 `live-app-msg-provider/pom.xml:40-44` 有），Spring Boot 3 默认不加载 `bootstrap.*`。**两条独立原因都指向同一结论：IP 路由默认不生效，退化成默认 failover 随机选址**——而这恰好解释了为什么“看起来能跑”但消息偶尔落到错节点后静默丢失。
2. **绑定 key 拼接方向三处不一致，`isOnline` 恒错。**
   写：`IM_BIND_IP_KEY + userId + appId`（`live-app-im-core-server/.../ImLoginMsgHandlerImpl.java:132`、`ImHeartBeatMsgHandlerImpl.java:57`、`ImLogoutMsgHandlerImpl.java:60`）；
   删：`IM_BIND_IP_KEY + appId + userId`（`.../handler/Tcp/TcpImCoreServerHandler.java:47`）；
   读：`IM_BIND_IP_KEY + appId + userId`（`live-app-im-provider/.../server/Impl/ImOnlineServerImpl.java:30`）。
   → 断开连接删不掉 key（TTL 5min 兜底），`ImOnlineRpc.isOnline` 永远返回 false。根因是 key 用字符串拼接、没有分隔符约束。
3. **所有 MQ 消费类都没有注册成 Spring Bean，整条 IM 下行链路是断的。**
   `ImMsgConsumer`（`live-app-msg-provider/.../Consumer/ImMsgConsumer.java:23`）、`ImAckConsumer`（`live-app-im-core-server/.../Consumer/ImAckConsumer.java:27`）、`SendGiftConsumer`（`live-app-gift-provider/.../consumer/SendGiftConsumer.java:34`）、`LivingRoomOnlineConsumer/OfflineConsumer` 都只 `implements InitializingBean` 而**没有 @Component/@Configuration/@Bean 注册点**（全仓 grep `@Bean` 只命中 redis-starter/web-starter/mq-starter 的 4 处）。`mq-starter` 的自动装配清单还把包名写成了 `org.example.mq.starter.*`，而实际类是 `com.example.mqstarter.*`（`live-app-framework/mq-starter/src/main/resources/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports:1-3`）→ 这些消费者永远不会启动，`rocketmq.consumer.*` 也从未配置。**问题：那第 4 步的消息到底谁消费？答不上来。**
4. **没有兜底、没有缓存、没有幂等；异常路径全靠“抛出去”。**
   - 无节点 → `RpcException("没有找到对应的服务器")`（`ImRouterClusterInvoker.java:46-48`），调用方 `SendGiftConsumer:90` 无 try/catch → MQ 消费异常 → 重投 → 重复送礼（只靠礼物 uuid 的 Redis 锁挡一次 5min）。
   - `batchSendMsg` 对离线用户静默跳过（`ImRouterServiceImpl.java:67-75`），调用方无法知道谁没收到。
   - 每次发送 1 次 Redis GET（群播 N 次），无本地缓存，热点房间是 Redis 单点压力。
   - 群播复杂度 `O(ips × n × m)`（`:83` 的双重遍历 + `List.contains`），且 `batchRouterMsg` 在目标节点是 `forEach` 串行 `onReceive`（`ImRouterHandlerRpcImpl.java:27-29`），**一次批量 RPC 里做 N 次 channel 写**，慢用户会拖住整批。
5. **工程完整性/一致性经不起追问。**
   - Dubbo 版本混用：`msg-provider` 用 **2.7.8**（`live-app-msg-provider/pom.xml:15,30`），其它用 3.2.0-beta.3。
   - 服务名撞车：`live-user-provide`（live-app-provide）、`live-user-provide`（id-generate）、`live-user-provider`（msg-provider）——三个不同进程三个近似名，Nacos 上排查会疯（`application.yml:22`、`:10`、`bootstrap.yml:4`）。
   - `msg-provider` / `im-provider` / `im-router-provider` 都**没有 `dubbo.registry.address` 与 `dubbo.protocol.port`**，`@DubboReference` 默认 `check=true`，按静态配置推断启动即失败（推断，未运行验证）；root pom 的 `<modules>` 里 msg-provider/msg-interface 还各重复一次（`pom.xml:15-18`）。
   - `im-provider`、`im-core-server` 连 `src/main/resources` 都没有；`t_sms`、IM 相关建表 SQL 不在仓库内。
   - 消费 tag 全写 `" "`（空格），生产者不设 tag；`sendGiftServiceTopicName` 这个 topic 常量生产了但**没有任何消费者订阅它**（`SendGiftConsumer:57` 订阅的是 `live_app_im_biz_msg_topic`）。
   - IM 在线判定有两套真相：`im:bind:ip:`（IM 侧）与 `LIVING_ROOM_USER_ENTER_KEY`（直播侧 Redis Set，`livingRoomServiceImpl.java:175`），二者不同步；且 `queryUserIdsByRoomId` 用 `SCAN` 全量拉取且**没有 `close()` Cursor**（`:177-182`），房间人一多就是慢查询 + 游标泄漏。
   - `ChannelHandlerContextCache` 仅以 userId 为 key（无 appId/device），多端登录互相顶号；TCP 与 WS 两个 `InitializingBean` 启动器共用静态 `SERVER_IP_ADDRESS` 和同一个 `qiyu.im.ws.port`（`WsImCoreServerStater.java:37`、`TcpImCoreServerStater.java:29`），且 `TcpImCoreServerStater` 类上没有 `@Configuration`（`WsImCoreServerStater.java:32-34` 有）→ TCP 服务其实不会启动（推断）。

---

## 8. 关键文件索引（相对路径 : 行号）

| 主题 | 位置 |
|---|---|
| 路由 SPI 登记（Cluster） | `live-app-im-router-provider/src/main/resources/META-INF/dubbo/internal/org.apache.dubbo.rpc.cluster.Cluster:1` |
| Cluster 实现 | `live-app-im-router-provider/src/main/java/com/example/liveappimrouterprovider/cluster/ImRouterCluster.java:14-18` |
| ClusterInvoker 过滤/兜底 | `live-app-im-router-provider/src/main/java/com/example/liveappimrouterprovider/cluster/ImRouterClusterInvoker.java:31-50` |
| router 业务（Redis 查 ip + set RpcContext） | `live-app-im-router-provider/src/main/java/com/example/liveappimrouterprovider/server/Impl/ImRouterServiceImpl.java:38-89` |
| router 对外 RPC | `live-app-im-router-interface/src/main/java/com/example/liveappimrouterinterface/Rpc/ImRouterRpc.java:13-25`；实现 `.../Rpc/ImRouterRpcImpl.java:17` |
| cluster 配置 | `live-app-im-router-provider/src/main/resources/bootstrap.yaml:1-3` |
| 绑定 key 常量 | `live-app-im-core-server-interface/src/main/java/com/example/liveappimcoreserverinterface/constants/ImCoreServerConstants.java:15,19` |
| 投递接口 / 目标节点 | `live-app-im-core-server-interface/.../rpc/ImRouterHandlerRpc.java:13-25`；`live-app-im-core-server/.../Server/Impl/ImRouterHandlerServerImpl.java:32-51` |
| 写绑定关系 | `live-app-im-core-server/.../handler/Impl/ImLoginMsgHandlerImpl.java:132-134` |
| im-provider 在线判断（顺序 bug） | `live-app-im-provider/src/main/java/com/example/liveappimprovider/server/Impl/ImOnlineServerImpl.java:30` |
| im-provider token | `live-app-im-provider/src/main/java/com/example/liveappimprovider/server/Impl/ImTokenServerImpl.java:25-26` |
| IM 下行编排 | `live-app-msg-provider/src/main/java/org/example/live/msg/provicer/Consumer/handler/Impl/MessageHandlerImpl.java:34-58` |
| 未注册的 biz 消费者 | `live-app-msg-provider/src/main/java/org/example/live/msg/provicer/Consumer/ImMsgConsumer.java:23,45` |
| 短信服务实现 | `live-app-msg-provider/src/main/java/org/example/live/msg/provicer/Service/impl/IMsgRpcServiceImpl.java:29,44-58` |
| 消息实体/表 | `live-app-msg-provider/src/main/java/org/example/live/msg/provicer/Dao/po/SmsPO.java:18-30` |
| 下行消息体 | `live-app-im-interface/src/main/java/com/example/liveappiminterface/dto/ImMsgBodyDto.java:15-41` |
| 业务码 | `live-app-im-core-server-interface/.../constants/ImMsgBizCodeEnum.java:11-15` |
| Topic 常量 | `live-app-common-interface/src/main/java/org/example/live/common/interfaces/Topic/ImCoreServerProviderTopicNames.java:13,18,23,28` |
| ack/延迟重投 | `live-app-im-core-server/.../Server/Impl/IMsgAckCheckServiceImpl.java:35,40,48-59`；`.../Consumer/ImAckConsumer.java:45-62` |
| 房间在线集合 | `live-app-live-provider/src/main/java/org/example/living/provider/Service/impl/livingRoomServiceImpl.java:174-183` |
| 配置真实值 | `live-app-provide/src/main/resources/application.yml:20-27`；`live-app-api/src/main/resources/dubbo.properties:1-2`；`live-app-msg-provider/src/main/resources/bootstrap.yml:1-13` |
