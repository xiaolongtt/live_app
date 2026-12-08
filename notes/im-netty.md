# IM 核心长连接服务（Netty）代码考古笔记

> 工程：`E:\work_learn\java\live_app`；版本：Spring Boot 3.0.4 + Dubbo 3.2.0-beta.3 + Netty 4.1.18.Final + RocketMQ（`rocketmq-spring-boot-starter` 2.2.0）+ Redis。
> 阅读范围：`live-app-im-core-server`、`live-app-im-core-server-interface`、`live-app-im-interface`、`live-app-common-interface`，以及与它们直接对打的 `live-app-im-provider`、`live-app-im-router-provider`、`live-app-msg-provider`、`live-app-live-provider`、`live-app-gift-provider`、`live-app-api` 的相关类。
> 行号基于当前 HEAD `abf19f6`；只读静态考古，未编译未运行，凡推断会标注「推断」。
> **仓库快照缺口（先记住，面试别吹过头）**：`live-app-im-core-server` 当前没有 `src/main/resources`（无 bootstrap.yml/application.yml），pom 里也没有 `spring-cloud-starter-alibaba-nacos-discovery/config`、没有 dubbo 的 nacos registry 依赖；`qiyu.im.ws.port` 只在 3 个类里被 `@Value` 引用。所以下文讲的是「代码设计意图 + 实际可执行路径」，配置层面的落地要单独说明。

---

## 0. 30 秒速记

- **一个非 Web 的 Spring Boot 进程**（`WebApplicationType.NONE`）里用 Netty 起 WebSocket 服务端，**不是 TCP 那套**（TCP starter 连 Spring 注解都没加，是死代码）。
- 连接登录后：本地 `ConcurrentHashMap<Long, ChannelHandlerContext>` 保 `userId -> ctx`；Redis 保 `im:bind:ip:{userId}{appId} -> {DUBBO_IP_TO_REGISTRY}:{DUBBO_PORT_TO_REGISTRY}`，TTL 60s，心跳续到 5 分钟。
- 上行：客户端任意业务消息统一转投 RocketMQ `live_app_im_biz_msg_topic`，由 msg-provider 消费、落库、算房间成员、再调 router 下发。
- 下行：业务方 `ImRouterRpc.sendMsg/batchSendMsg` → 查 Redis 拿用户所在 IM 节点 ip:port → `RpcContext.put("IP")` → 自定义 Dubbo Cluster 按 ip:port 精确调用那台 IM 节点的 `ImRouterHandlerRpc` → 本地 map 找 ctx → `writeAndFlush`。
- 可靠性只做了「服务端→客户端」一次 5s 延迟 ACK 重发（`delayTimeLevel(2)`），**没有离线消息、没有上行 ACK、没有 msgId 幂等**，而且 ACK 的 handler / consumer 都没有被注册成 Bean（链路实际没跑起来）。
- 房间广播没有本地 RoomChannel/ChannelGroup，房间成员集合落在 live-provider 的 Redis Set `livingRoomUserEnter:{roomId}:{appId}`（TTL 12h）。

---

## 1. Netty 服务端启动与线程模型

### 1.1 启动入口

| 项 | 内容 | 位置 |
|---|---|---|
| 启动类 | `LiveAppImCoreServerApplication`，`@SpringBootApplication` + `@EnableDubbo` | `live-app-im-core-server/src/main/java/com/example/liveappimcoreserver/LiveAppImCoreServerApplication.java:12-19` |
| Web 类型 | `springApplication.setWebApplicationType(WebApplicationType.NONE)` → 没有 Tomcat，只有 Netty 和 Dubbo | 同上 `:18` |
| TCP 启动器 | `TcpImCoreServerStater implements InitializingBean`，但**类上没有 `@Component`/`@Configuration`**，本模块及全仓 Java 代码里也没有为它注册 `@Bean`（已 grep 类名与 `@Bean`）→ 不会成为 Spring Bean，`afterPropertiesSet` 不会执行，是死代码 | `.../stater/TcpImCoreServerStater.java:26`（对比 `WsImCoreServerStater.java:32` 的 `@Configuration @RefreshScope`） |
| WS 启动器 | `WsImCoreServerStater`，`@Configuration + @RefreshScope + InitializingBean`，`afterPropertiesSet` 里起一条名为 `qiyu-live-im-server-ws` 的线程去跑 `startApplication()` | `.../stater/WsImCoreServerStater.java:32-34, 90-104` |
| 端口 | 两个启动器都读 `${qiyu.im.ws.port}`；api 侧把 ws 地址硬编码成 `host:8086`、tcp 硬编码 `host:8085`，可反推 **ws 端口 8086、tcp 端口 8085** | `WsImCoreServerStater.java:37-38`、`TcpImCoreServerStater.java:29-30`、`live-app-api/src/main/java/org/example/live/user/api/Service/Impl/ImServerImpl.java:47-48` |

### 1.2 线程模型

`WsImCoreServerStater.startApplication()`（`:47-88`）：

```java
NioEventLoopGroup bossGroup = new NioEventLoopGroup();     // :49 处理 accept
NioEventLoopGroup workerGroup = new NioEventLoopGroup();   // :51 处理 read/write
bootstrap.group(bossGroup, workerGroup);
bootstrap.channel(NioServerSocketChannel.class);
```

- 都是无参构造：`NioEventLoopGroup()` 默认线程数 = `max(1, io.netty.eventLoopThreads)`，未显式设置时是 **CPU 核数 × 2**。因此 **boss 也被开成了 2×CPU 个线程**（正常应 `new NioEventLoopGroup(1)`），这是典型浪费。
- 没有任何业务线程池：`channelRead0` 里的 JSON、Redis、RocketMQ、Dubbo 调用全部在 **worker EventLoop 线程**上同步执行（见 §6、§9）。一个慢 RPC（Dubbo 默认超时 1000ms）会阻塞该 EventLoop 上其余连接的所有 IO。
- **没有设置任何 TCP 参数**：没有 `option(ChannelOption.SO_BACKLOG, ...)`、没有 `childOption(ChannelOption.SO_KEEPALIVE, true)`、没有 `TCP_NODELAY`、没有 `SO_RCVBUF/SO_SNDBUF`，也没有 write buffer water mark → 全部走 Netty 默认值（child `SO_KEEPALIVE` 默认 false，backlog 取 `NetUtil.SOMAXCONN`）。面试被问「TCP 参数怎么调的」只能回答「没调，用默认」。
- **没有 `IdleStateHandler`，也没有 `userEventTriggered`**（全仓 grep 无匹配），所以服务端没有读空闲检测；心跳完全靠业务包 + Redis 记录（见 §4、§6）。

### 1.3 WS pipeline 顺序（实际生效）

`WsImCoreServerStater.java:56-71`，`ChannelInitializer.initChannel` 中按顺序 `addLast`：

| 序号 | Handler | 作用 | 位置 |
|---|---|---|---|
| 1 | `HttpServerCodec` | HTTP 编解码（握手需要） | `:62` |
| 2 | `ChunkedWriteHandler` | 大块写支持 | `:64` |
| 3 | `HttpObjectAggregator(8192)` | 把 HTTP 分段聚合成 `FullHttpRequest`，**上限 8KB**（只作用于握手阶段的 HTTP 请求；握手成功后 `WebSocketServerHandshaker` 会把它从 pipeline 移除，之后 WS 数据帧不受此限） | `:66` |
| 4 | `WebsocketEncoder`（自定义，outbound） | `ImMsg -> TextWebSocketFrame(JSON)` | `:67` |
| 5 | `WsSharkHandler`（`@Sharable`） | WS 握手 + close frame 处理 | `:68` |
| 6 | `WsImCoreServerHandler`（`@Sharable`） | 业务统一入口，交给工厂分发 | `:69` |

握手后 `WebSocketServerHandshaker` 会在 pipeline 里替换掉 HTTP codec、插入它自己的 ws decoder/encoder；之后数据流 = `wsdecoder → WsSharkHandler → WsImCoreServerHandler`，下行 = `WsImCoreServerHandler → WsSharkHandler(跳过，纯 inbound) → WebsocketEncoder → wsencoder`。注意自定义 `WebsocketEncoder` 里用的是 `ctx.channel().writeAndFlush(...)`（`common/WebsocketEncoder.java:24`）而不是 `ctx.writeAndFlush(...)`：会从 tail 重新走一遍 pipeline，**并且原 `write` 传进来的 `ChannelPromise` 永远不会完成**（没有 `super.write`）。

### 1.4 TCP pipeline（未启用的历史实现）

`TcpImCoreServerStater.java:46-56`，pipeline 只有 3 个：`ImMsgEncoder → ImMsgDecoder → TcpImCoreServerHandler`。

- 它和 WS 用同一个属性 `${qiyu.im.ws.port}`，若真注册成 Bean 会和 WS **端口冲突**（除非两处配置不同值——但属性名相同，做不到）。
- `TcpImCoreServerHandler` 是 `@Component` 但**没有 `@Sharable`**（`handler/Tcp/TcpImCoreServerHandler.java:20-21`），且是通过 `applicationContext.getBean(...)` 每连接加入 pipeline：Netty 会因同一个非共享 handler 被加入第二个 pipeline 而抛 `ChannelPipelineException`，即 TCP 服务最多只能服务 1 个连接。
- 结论：TCP 链路在本仓库是**不可用/未完成**的代码，面试若被问「TCP 和 WS 怎么同时支持」，要能主动说出这个现状。

### 1.5 启动兜底与关闭

- 启动时强依赖两个环境变量：`DUBBO_IP_TO_REGISTRY`、`DUBBO_PORT_TO_REGISTRY`，缺一即 `throw new IllegalArgumentException("启动参数中的注册端口和注册ip不能为空")`（`WsImCoreServerStater.java:78-83`）。
- 拼成 `ip:port` 后写入静态字段 `ChannelHandlerContextCache.setServerIpAddress(...)`（`:83`），这个值就是后续 Redis 在线绑定里存的「用户在线节点」。
- 优雅关闭：`Runtime.getRuntime().addShutdownHook` 里只 `bossGroup.shutdownGracefully(); workerGroup.shutdownGracefully();`（`:73-76`），**不清理本地 map、不删 Redis 绑定、不发下线 MQ、不向在线客户端推 close 帧**。
- `@RefreshScope` 的坑（推断）：配置刷新后 `WsImCoreServerStater` 会重建，但旧 Netty 线程和端口不会释放，再次 `afterPropertiesSet` 大概率 bind 失败（端口占用）；这属于「Nacos 动态刷新 + Netty 服务」没有对齐。

---

## 2. 自定义协议

### 2.1 TCP 二进制协议（`ImMsg`）

`common/ImMsg.java:16-36`，字段顺序与编码器 `common/ImMsgEncoder.java:16-25` 一致：

| 偏移 | 字段 | 类型/长度 | 说明 |
|---|---|---|---|
| 0 | `magic` | `short`（2B） | 固定 `18673`（0x48F1），来自 `ImConstants.DEFAULT_MAGIC_NUMBER` |
| 2 | `len` | `int`（4B） | body 字节长度 |
| 6 | `code` | `int`（4B） | 消息类型，见 §2.2 |
| 10 | `body` | `len` B | 实际是 UTF-8 JSON 字符串（`ImMsgBodyDto`） |

- 没有版本号、没有序列化类型字段、没有校验和、没有 msgId 在头部（msgId 在 body 里）。
- 编码器：`MessageToByteEncoder<ImMsg>`，Netty 默认大端写 `short/int`（`ImMsgEncoder.java:18-24`）。
- 解码器：`ImMsgDecoder extends ByteToMessageDecoder`，`BASE_LEN = 2+4+4`（`common/ImMsgDecoder.java:20`），手写读头：magic 不对 `ctx.close()`（`:26-29`），`readableBytes()<len` 也直接 `ctx.close()`（`:34-37`），**并且 decode 方法最后一行无条件 `channelHandlerContext.close()`（`:48`）**。也就是说 TCP 通道收到第一条完整消息后就会被关掉，半包也会立刻被关掉——这个解码器实际不可用。
- 没有直接用 Netty 的 `LengthFieldBasedFrameDecoder`（虽然协议头天然适配 `maxFrameLength=?, lengthFieldOffset=2, lengthFieldLength=4, lengthAdjustment=0`），也没有最大 body 限制——理论上一个伪造的超大 `len` 会等不到数据直到连接被关，属于拒绝服务面。

### 2.2 消息类型枚举全集

`live-app-im-interface/src/main/java/com/example/liveappiminterface/constants/ImCodeEnum.java:10-15`：

| code | 枚举 | 含义 | 处理类 |
|---|---|---|---|
| 1000 | `WS_FIRST_MSG` | ws 首次连接消息包 | **未使用**（工厂没注册） |
| 1001 | `IM_LOGIN` | 登录消息包 | `ImLoginMsgHandlerImpl` |
| 1002 | `IM_LOGOUT` | 登出消息包 | `ImLogoutMsgHandlerImpl` |
| 1003 | `IM_MSG_BODY` | 业务消息包（上行/下行都用它） | `ImSimpleMsgHandlerImpl` |
| 1004 | `IM_HEARTBEAT` | 心跳 | `ImHeartBeatMsgHandlerImpl` |
| 1005 | `IM_ACK_MSG` | 客户端回 ACK | `AckImMsgHandlerImpl` |

业务子类型 `bizCode`（`live-app-im-core-server-interface/.../constants/ImMsgBizCodeEnum.java:11-15`）：`5555` 直播间聊天、`5556` 送礼成功、`5557` 送礼失败、`5558` PK 送礼成功、`5559` PK 连线（后两个未使用）。`appId`：`AppIdEnum.LIVE_BIZ = 10001`（`live-app-im-interface/.../constants/AppIdEnum.java:10`）。

### 2.3 body DTO

`live-app-im-interface/.../dto/ImMsgBodyDto.java:15-42`：`msgId`(String)、`appId`(int)、`userId`(Long)、`token`(String)、`bizCode`(int)、`data`(String，业务 JSON 二次嵌套)。上行聊天时 `data` 里再套 `MessageDTO`（`live-app-msg-interface/.../dto/MessageDTO.java:16-36`：userId、roomId、senderName、senderAvtar、type、content、createTime/updateTime）。

### 2.4 WS 上的「协议」

WS 没有二进制帧协议，客户端发的是文本帧 JSON，服务端 `WsImCoreServerHandler.wsMsgHandler`（`handler/Ws/WsImCoreServerHandler.java:55-70`）手工拼回 `ImMsg`：

```java
JSONObject jsonObject = JSON.parseObject(text, JSONObject.class);
imMsg.setMagic(jsonObject.getShortValue("magic"));   // 仍要求 magic=18673，否则心跳 handler 会关连接
imMsg.setLen(jsonObject.getIntValue("len"));         // 解析但没用到
imMsg.setCode(jsonObject.getIntValue("code"));
imMsg.setBody(jsonObject.getString("body").getBytes()); // 默认字符集，且假定 body 是明文 JSON 字符串
```

下行 `WebsocketEncoder`（`common/WebsocketEncoder.java:18-25`）把整个 `ImMsg` 用 fastjson 序列化成 `{"magic":18673,"len":...,"code":...,"body":...}`，其中 `body` 是 `byte[]`——fastjson 默认把 `byte[]` 序列化成 Base64/数组（取决于版本），与入站的 `getString("body").getBytes()` 不对称；这是客户端必须自己对齐的隐藏协议。
另外：登录/心跳/登出这些 handler 的入参 `magic` 在 WS 路径上是由客户端 JSON 里的 `"magic"` 字段决定的，缺省为 0 → 心跳 handler 直接 `ctx.close()`。

---

## 3. Handler 分发

### 3.1 继承体系

```
ChannelInboundHandlerAdapter
 └── WsSharkHandler（@Sharable，握手 + Close 帧）                handler/Ws/WsSharkHandler.java:32

SimpleChannelInboundHandler（裸类型，未写泛型）
 ├── TcpImCoreServerHandler（@Component，channelInactive 清资源） handler/Tcp/TcpImCoreServerHandler.java:21
 └── WsImCoreServerHandler（@Component @Sharable）              handler/Ws/WsImCoreServerHandler.java:24-26
```

`WsImCoreServerHandler.channelRead0`（`:34-38`）只判断 `msg instanceof WebSocketFrame`，然后进 `wsMsgHandler`；业务分发本身不在 Netty handler 里，而是**策略模式 + Spring 注入的 Map**：

- 接口 `SimpleHandler.handle(ChannelHandlerContext ctx, ImMsg imMsg)`（`handler/SimpleHandler.java:12-19`）。
- 工厂接口 `ImHandlerFactory.createHandler(ctx, imMsg)`（`handler/ImHandlerFactory.java:12-19`）。
- 实现 `ImHandlerFactoryImpl`（`handler/Impl/ImHandlerFactoryImpl.java:22-46`）：`private static final Map<Integer, SimpleHandler> handlerMap = new HashMap<>()`（`:27`），在 `afterPropertiesSet()` 里从 `ApplicationContext` 按类取 Bean 填 5 个 code（`:40-46`），`createHandler` 直接 `handlerMap.get(code)`，**取不到就 `throw new IllegalArgumentException("No handler found for code: ...")`**（`:31-38`）。
- 这是「Spring 容器 + 静态 Map 注册表」的做法，不是 `@PostConstruct`，也不是 `Map<ImCodeEnum, SimpleHandler>` 自动注入（`applicationContext.getBeansOfType` 没用），新增消息类型必须改 `afterPropertiesSet()` 这一处。

### 3.2 各消息处理路径（逐条）

**① 登录（code 1001，`ImLoginMsgHandlerImpl`，`handler/Impl/ImLoginMsgHandlerImpl.java`）**
1. `handle`（`:58-83`）：body 空 → `ctx.close()` + 抛异常；`JSON.parseObject` 成 `ImMsgBodyDto`；取 `token/userId/appId`。
2. 参数校验 `token == null || token.isEmpty() || userId <= 1000 || appId <= 10000` 就关连接 + 抛异常（`:71-74`）。注意 `userId` 是 `Long`，缺字段时自动拆箱 NPE（此时还没 close）。
3. 通过 Dubbo `ImTokenRpc.getUserIdByToken(token)` 校验 token（`:75`）；token 对不上 → close + 抛异常。
4. `loginSuccessHandler(ctx, userId, appId, null)`（`:116-137`）：
   - `ChannelHandlerContextCache.put(userId, ctx)`（本地 map）；
   - `ImContextUtils.setUserId/setAppId`（channel attr）；
   - 回一个 code=1001 的 `ImMsgBodyDto{appId=LIVE_BIZ, data="success"}`，注意 **appId 写死成 `AppIdEnum.LIVE_BIZ`，不是请求里的 appId**（`:127`）；
   - Redis `SET im:bind:ip:{userId}{appId} = serverIpAddress EX 60`（`DEFAULT_HEART_BEAT_TIME*2`，`:132-134`）；
   - `ctx.writeAndFlush(...)`；
   - `sendMqMsg(userId, appId, null)` → topic `im_online_topic`，body `ImOnlineDTO`（`:91-106`）。

**② WS 握手即登录（绕开 1001 的路径，`WsSharkHandler`，`handler/Ws/WsSharkHandler.java`）**

这是**实际客户端走的路**：URI 格式 `/{token}/{userId}/{code}/{roomId}`（代码注释里还写了另一种 `?token=&userId=` 的旧格式，未实现）。
1. `channelRead`（`:45-58`）：`FullHttpRequest` → `handleHttpRequest`；`CloseWebSocketFrame` → `webSocketServerHandshaker.close(...)`；其它 → `fireChannelRead` 给下一个 handler。
2. `handleHttpRequest`（`:60-100`）：`uri.split("/")` 取 `paramArr[1]=token、[2]=userId、[3]=code、[4]=roomId`；先查 token 归属 `imTokenRpc.getUserIdByToken(token)`，**再拿 token 中 `%` 之后的部分当 appId**：`Integer.parseInt(token.substring(token.indexOf("%") + 1))`（token 由 `ImTokenServerImpl.createTmLoginToken` 生成为 `UUID + "%" + appId`，见 `live-app-im-provider/.../server/Impl/ImTokenServerImpl.java:24-28`，Redis 存 token→userId，**TTL 5 分钟**），最后才判断 `queryUserId == null || !queryUserId.equals(userId)`。
3. 校验通过后 `wsFactory.newHandshaker/ handshake`；成功后若 `code == ParamCodeEnum.LIVING_ROOM_LOGIN.getCode()`（内部枚举，值 1001，`:102-120`）就取 `roomId`，然后**直接调用 `loginMsgHandler.loginSuccessHandler(ctx, userId, appId, roomId)`**（`:93-97`）——即握手成功 = 登录成功，登录包体被跳过。
4. 所以进入直播间 = 用带 roomId 的 WS URI 握手；退出直播间 = 连接断开（但没有真正被消费的下线事件，见 §4/§6）。

**③ 心跳（code 1004，`ImHeartBeatMsgHandlerImpl`，`handler/Impl/ImHeartBeatMsgHandlerImpl.java`）**
1. 校验 magic（`:33-36`）与 body；解析 `userId/token/appId`，并做与登录相同的 `userId<=1000 || appId<=10000` 校验（`:42-49`）。
2. **不校验 token 是否属于该 channel 的 userId，也不校验 body.userId 与 channel attr 是否一致** → 任何人可以替别人续期/写心跳。
3. Redis ZSet：`key = "im:heartbeat:userid+appid:" + userId % 10000 + appId`（`ImConstants.REDIS_ZSET_USER_ID_MOD=10000`，`ImConstants.java:17,21`），`ZADD key score=nowMillis member=userId`（`:83-85`）；`ZREMRANGEBYSCORE key 0 now-60000` 清 60s 前的旧记录（`:71-74`）；`EXPIRE key 300s`（`:55`）。
4. 续期在线绑定：`EXPIRE im:bind:ip:{userId}{appId} 300s`（`:57`）——注意登录时是 60s，心跳后变成 300s，两处 TTL 不一致。
5. 回一个 code=1004 的 `{userId, appId, data:"success"}`（`:59-64`）。

**④ 登出（code 1002，`ImLogoutMsgHandlerImpl`，`handler/Impl/ImLogoutMsgHandlerImpl.java`）**
1. `handle`（`:43-64`）：从 channel attr 取 userId/appId，空则 close + 抛异常；回 code=1002 成功包。
2. `ChannelHandlerContextCache.remove(userId)`；`DEL im:bind:ip:{userId}{appId}`；清 attr；`ctx.close()`。
3. 文件里还有一个 `logoutHandler(ctx,userId,appId)`（`:66-79`）给 WS 的 `channelInactive` 用：只回包 + 清 attr + close，**不删本地 map、不删 Redis 绑定**。
4. 文件里还定义了下线 MQ `sendMqMsg(...)`（`:87-102`，topic `im_offline_topic`），但**没有任何地方调用它**（grep 全仓仅此定义）→ `im_offline_topic` 从来没有被生产过。

**⑤ 业务消息（code 1003，`ImSimpleMsgHandlerImpl`，`handler/Impl/ImSimpleMsgHandlerImpl.java`）**
1. `handle`（`:25-49`）：从 channel attr 取 userId/appId（没有则 close + 异常）、校验 body。
2. **不加任何业务校验，把原 body 原样丢进 RocketMQ**：`new Message(); setBody(body); setTopic("live_app_im_biz_msg_topic"); mqProducer.send(message)`（`:40-47`）。上行消息在 IM 核心服务里只有「收 + 转投」两件事，没有落库、没有 msgId 生成、没有回 ACK。

**⑥ ACK（code 1005，`AckImMsgHandlerImpl`，`handler/Impl/AckImMsgHandlerImpl.java`）**
从 channel attr 取 userId/appId（为空 close + 异常），然后 `JSON.parseObject(imMsg.getBody(), ImMsgBodyDto.class)`（fastjson2，直接吃 `byte[]`）并调用 `imMsgAckCheckService.doMsgAck(dto)`（`:22-32`）删除 Redis ack 记录。
**但 `AckImMsgHandlerImpl` 类上没有 `@Component`**（`:18`），而工厂注册时用的是 `applicationContext.getBean(AckImMsgHandlerImpl.class)`（`ImHandlerFactoryImpl.java:45`）→ 当前快照下这个 Bean 不存在，`afterPropertiesSet` 会抛 `NoSuchBeanDefinitionException`（启动即失败），ACK 处理入口实际上没落地。

**⑦ 踢人：没有实现。** 全仓没有 kick/forceLogout/重复登录检测；唯一相关的行为是登录时 `ChannelHandlerContextCache.put` 直接覆盖旧 ctx。

---

## 4. 在线状态与连接管理

### 4.1 本地容器（只有 userId→ctx，没有房间容器）

| 结构 | 类型 | 内容 | 位置 |
|---|---|---|---|
| `channelHandlerContextMap` | `static Map<Long, ChannelHandlerContext>` = `ConcurrentHashMap` | **key 只有 userId，没有 appId**；value 是 ctx 不是 Channel | `common/ChannelHandlerContextCache.java:32-41` |
| `SERVER_IP_ADDRESS` | `static String`，**非 volatile** | 启动时写入 `DUBBO_IP_TO_REGISTRY:DUBBO_PORT_TO_REGISTRY`，默认值 `"SERVER_IP_ADDRESS"` | 同上 `:19-27` |
| channel attr | `AttributeKey<Long> USER_ID` / `AttributeKey<Integer> APP_ID` / `AttributeKey<Integer> ROOM_ID` | 登录时绑定；`ROOM_ID` 只写不读（全仓无 `getRoomId` 调用） | `common/ImContextAttr.java:15,19,24`、`common/ImContextUtils.java:17-77` |

- **没有本地 `roomId -> Set<userId>` / ChannelGroup**：房间广播不依赖 IM 节点本地内存（见 §7）。
- 线程安全：`ConcurrentHashMap` 本身安全，但「检查 + 覆盖 + 删除」没有原子性（见 §4.4、§6）。

### 4.2 Redis 里到底存了什么

| Redis key（示例） | 结构 | value/score | 写入 | 过期 | 用途 |
|---|---|---|---|---|---|
| `im:bind:ip:12345678910001` | String | `192.168.1.10:20880`（环境变量拼的 Dubbo 端点） | 登录 `ImLoginMsgHandlerImpl.java:132-134` | 60s，心跳续 300s | router 按用户查「在线节点」；`isOnline` 靠 `hasKey` |
| `im:heartbeat:userid+appid:678910001` | ZSet | member=userId，score=心跳毫秒时间戳 | 心跳 `ImHeartBeatMsgHandlerImpl.java:83-85` | 300s | 心跳记录；每次心跳顺手清 60s 前的成员 |
| `im:msg:ack:42:10001`（userId%100 + ":" + appId） | Hash | field=msgId，value=重试次数（Integer 1/2） | ACK 服务 `IMsgAckCheckServiceImpl.java:38-41` | **无 TTL**（字段删完 hash 自动消失） | 下行消息等待客户端 ACK |
| `livingRoomUserEnter:{roomId}:{appId}` | Set | userId | **不是 IM 核心服务写的**，是 live-provider 消费 `im_online_topic` 后 `SADD`（`live-app-live-provider/.../Service/impl/livingRoomServiceImpl.java:60-66`） | 12h | 房间成员；广播时用它算收件人 |

房间 Set 的 key 常量在 `live-app-live-interface/.../constants/LivingRoomRedisKey.java:12`。

### 4.3 在线绑定的写入/清理路径（一致性问题重灾区）

| 动作 | 代码 | key 拼接 | 结果 |
|---|---|---|---|
| 登录写绑定 | `ImLoginMsgHandlerImpl.java:132-134` | `"im:bind:ip:" + userId + appId` | ✅ 正确 |
| 心跳续期 | `ImHeartBeatMsgHandlerImpl.java:57` | `+ userId + appId` | ✅ |
| 路由读绑定 | `live-app-im-router-provider/.../server/Impl/ImRouterServiceImpl.java:45,67` | `+ userId + appId` | ✅ |
| 正常登出删 | `ImLogoutMsgHandlerImpl.java:60` | `+ userId + appId` | ✅ |
| WS 断开（channelInactive→logoutHandler） | `WsImCoreServerHandler.java:46-53` + `ImLogoutMsgHandlerImpl.java:66-79` | **不删** | ❌ 残留 60s~300s，map 也残留 |
| TCP 断开（channelInactive） | `TcpImCoreServerHandler.java:47` | `+ appId + userId` | ❌ 顺序反了，删不掉 |
| 在线判断 | `live-app-im-provider/.../server/Impl/ImOnlineServerImpl.java:30` | `+ appId + userId` | ❌ 永远 `false`（除非 userId==appId） |

结论：**「用户在线状态」在两处用两套 key 顺序**，`ImOnlineRpc.isOnline` 实际上永远返回 false（且该 RPC 当前没有任何调用方）；TCP 路径还会留下脏 key（靠 TTL 兜底）；WS 异常断线既不删 Redis 也不删本地 map，靠下一次登录覆盖 + TTL 自愈。

### 4.4 本地 + Redis 双写一致性

- 写顺序：本地 map → channel attr → 回登录成功 → Redis bind → MQ 在线事件。任何一步失败都不会回滚：
  - Redis 写失败 → 用户本地在线、客户收到 success，但 router 查不到 ip → 别人发给他的消息在 router 层直接抛异常（消息丢失）。
  - MQ 投递失败 → 用户在房间 Set 里不存在 → 收不到房间广播（且日志里 `sendLoginMQ` 的 catch 只打日志，`ImLoginMsgHandlerImpl.java:100-105`）。
- 读路径是两套数据源：**router 只看 Redis**（`im:bind:ip:`），**下发只看本地 map**。Redis 有、本地无（进程重启/漂移）→ router 调用打到该节点，`sendMsgToClient` 返回 false 直接丢消息；本地有、Redis 无（过期）→ 消息根本不会路由过来。
- 节点宕机：绑定 key 最长活 300s（心跳续期），期间 router 仍然把消息路由到死节点，`ImRouterClusterInvoker` 没有兜底（详见 `notes/im-router-msg.md`）→ 消息丢失。
- 没有 repair/对账机制，也没有「连接关闭时异步删 key」的补偿任务。

---

## 5. ACK 与可靠性

### 5.1 只有「服务端 → 客户端」的下行 ACK

链路：`ImRouterHandlerServerImpl`（`Server/Impl/ImRouterHandlerServerImpl.java`）：

1. `onReceive(dto)`（`:31-38`）：`sendMsgToClient(dto)` 返回 true 才 `recordMsgAck(dto, 1)` + `sendDelayMsg(dto)`；返回 false 时**什么都不做**（用户不在线 = 消息丢弃，无离线存储、无重试）。
2. `sendMsgToClient(dto)`（`:40-51`）：
   - `ChannelHandlerContext channel = ChannelHandlerContextCache.get(userId)`（只按 userId，忽略 appId）；
   - **`dto.setMsgId(UUID.randomUUID().toString())`**（`:45`，每次下发都重新生成）；
   - `ImMsg.build(ImCodeEnum.IM_MSG_BODY.getCode(), JSON.toJSONString(dto))` → `channel.writeAndFlush(imMsgResp)`。
3. ACK 记录 `IMsgAckCheckServiceImpl`（`Server/Impl/IMsgAckCheckServiceImpl.java`）：
   - `recordMsgAck`：`HSET im:msg:ack:{userId%100}:{appId} {msgId} {times}`（`:38-41`）；
   - `sendDelayMsg`：向 topic `live_app_im_ack_msg_topic` 发**延迟消息**，`message.setDelayTimeLevel(2)`（`:52`，RocketMQ 延迟等级 1=1s、2=5s，注释也写了「等级为2，即5s后发送」）；
   - `doMsgAck`：`HDEL` 该 field（`:34-36`）；
   - `getMsgAckTimes`：`HGET`，查不到（null）返回 -1（`:61-66`）。
4. 消费器 `Consumer/ImAckConsumer.java:37-64`：group = `groupName + "_ImAckConsumer"`、`CONSUME_FROM_FIRST_OFFSET`、batch=1、订阅 `live_app_im_ack_msg_topic`、tag 表达式写成 `" "`（空格，生产端从不设 tag）；核心判断：
   - `ackTimes < 0` → 已 ACK 或已放弃，直接 success（`:49-51`）；
   - `ackTimes < 2` → `recordMsgAck(times+1)`、`sendDelayMsg`、`routerHandlerService.sendMsgToClient(dto)` 重发（`:53-57`）；注释「只支持一次重发」；
   - 否则 `doMsgAck` 放弃（`:58-60`）。
   - 实际时序：t0 记录 1 并发送（msgId=A）；t+5s 重发一次（`sendMsgToClient` 会给**新的 msgId=B**）并记录 A=2；t+10s 消费第二条延迟消息时 `A=2` 不满足 `<2`，删掉 A。所以总发送 2 次，ACK 窗口约 5s，第 10s 的那条延迟消息只是清尾。
5. 客户端回 ACK：code=1005 + `ImMsgBodyDto{msgId=...}`，由 `AckImMsgHandlerImpl` 删除对应 field。

**已知问题（都会在面试被追）**：
- `AckImMsgHandlerImpl` 没有 `@Component`（`handler/Impl/AckImMsgHandlerImpl.java:18`），但 `ImHandlerFactoryImpl.java:45` 用 `getBean(AckImMsgHandlerImpl.class)` 注册它 → 启动时就会 `NoSuchBeanDefinitionException`。
- `ImAckConsumer` 类上**没有 `@Component`**，本模块与全仓 Java 代码里也没有为它注册 `@Bean`（`ImAckConsumer.java:27`）→ 这个消费者在当前快照里根本不会启动，ACK 重发链路等于没有。
- 即使启动，`:47` 用 `list.get(0).getBody().toString()` 把 `byte[]` 转字符串，得到的是 `[B@xxxx` 而非 JSON，`JSON.parseObject` 必抛异常。
- 重发时 `sendMsgToClient` 重新生成 msgId（A→B），而 ack 计数仍记在 A 上：客户端 ACK B 删不到记录，A 要等第 10s 的消费才会被删；客户端也无法用 msgId 对重复消息去重（两次 msgId 不同）。
- 离线时 `sendMsgToClient` 返回 false，`onReceive` 不记录不重发 → **没有离线消息**（msg-provider 里 grep 不到任何 offline 相关代码，IM 核心也没有离线落库/拉取接口）。

### 5.2 没有「客户端 → 服务端」的上行 ACK

上行 `IM_MSG_BODY` 只会被转投 MQ，IM 核心不返回任何 ack 包；可靠性依托 RocketMQ 的「生产者重试 + 消费者重试」，而当前仓库里 msg-provider 的消费者（`live-app-msg-provider/.../Consumer/ImMsgConsumer.java:46-52`）无论业务处理是否成功都返回 `CONSUME_SUCCESS`（异常会抛出去变成 RETRY，但业务重复无幂等）。

### 5.3 消息去重（msgId 幂等）

- IM 核心：**完全没有**。上行 body 原样转投，没有 msgId 落库/去重表，也不校验重复。
- 唯一能看到幂等的地方在下游送礼链路：`SendGiftConsumer` 用 `SETNX SEND_GIFT_LOCK_KEY + uuid`（`live-app-gift-provider/.../consumer/SendGiftConsumer.java:61-66`，5 分钟）避免重复扣款，这说明作者知道要幂等，但没把它做到 IM 通道上。

---

## 6. 断线重连、重复登录互踢、心跳超时、优雅关闭

**断线重连（客户端侧逻辑，服务端无感知）**：token 在 Redis 只有 5 分钟（`ImTokenServerImpl.java:26`），所以重连前一般要重新调 `POST /im/getConfig`（`live-app-api/.../controller/ImController.java:28-31`）拿新 token + ws 地址（`ImServerImpl.getConfig`，`:33-49`），再按 `/{token}/{userId}/{code}/{roomId}` 握手。服务端不做旧连接清理。

**重复登录/互踢**：
- 无互踢。新连接登录直接 `put` 覆盖 `userId -> ctx`（`ChannelHandlerContextCache.java:36-38`），旧连接**不会收到任何通知/close**。
- 时序风险：旧连接若随后执行显式登出 `handle`，会 `ChannelHandlerContextCache.remove(userId)`（`ImLogoutMsgHandlerImpl.java:58`），把**新连接**的映射删掉；TCP 的 `channelInactive` 同样无条件 remove（`TcpImCoreServerHandler.java:49`）。新连接因此从本地 map 消失（但 Redis 绑定还在），后续消息下发失败。
- WS 异常断线走 `logoutHandler`，不 remove map → 本地 map 残留已关闭 ctx（泄漏，直到下一次登录覆盖）。

**心跳超时清理**：
- 服务端没有 `IdleStateHandler`，也没有定时任务扫描心跳 ZSet/本地 map 去关闭僵尸连接。
- `ZREMRANGEBYSCORE` 只在「有人发心跳」时顺带清理该分片 60s 前的成员；**没人再发心跳的分片只会随 300s TTL 整体消失，不会触发任何关连接动作**。TCP 半开连接（拔网线）要等操作系统/Netty 自己感知，服务端没有业务层兜底。

**优雅关闭**：只 shutdown 两个 EventLoopGroup（`WsImCoreServerStater.java:73-76`），不主动给客户端发 close、不删在线绑定、不发下线 MQ。

---

## 7. 与 Dubbo / 业务方的接口（消息如何推到指定连接）

### 7.1 对外接口清单

| 接口 | 提供方 | 消费方 | 作用 |
|---|---|---|---|
| `ImTokenRpc`（`createTmLoginToken/getUserIdByToken`） | `live-app-im-provider/.../Rpc/ImTokenRpcImpl.java:14-29` | api、IM 核心服务（登录/握手） | token 发放/校验（Redis，5 分钟） |
| `ImOnlineRpc`（`isOnline`） | `live-app-im-provider/.../Rpc/ImOnlineRpcIml.java:14-22` | **当前无调用方** | 判断在线（key 顺序 bug，恒 false） |
| `ImRouterRpc`（`sendMsg/batchSendMsg`） | `live-app-im-router-provider/.../Rpc/ImRouterRpcImpl.java:17-30` | msg-provider、gift-provider | 业务方下发消息的入口 |
| `ImRouterHandlerRpc`（`routerMsg/batchRouterMsg`） | `live-app-im-core-server/.../Rpc/ImRouterHandlerRpcImpl.java:17-29` | router-provider（被路由过去的 Dubbo 调用） | IM 节点收到后写本地 channel |
| HTTP `POST /im/getConfig` | `live-app-api/.../controller/ImController.java:28-31` | 客户端 | 返回 token + ws/tcp 地址 |

### 7.2 一条消息从发送到「推到指定连接」的完整路径

**A. 房间聊天（5555）**

```
Client --(ws, code=1003, body{appId,userId,bizCode:5555,data:MessageDTO})--> IM 节点
IM 节点 ImSimpleMsgHandlerImpl 原样转投 MQ: live_app_im_biz_msg_topic        (ImSimpleMsgHandlerImpl.java:40-47)
msg-provider ImMsgConsumer 消费 → MessageHandlerImpl.handleMsg                (ImMsgConsumer.java:46-52 / MessageHandlerImpl.java:34-58)
   ├─ bizCode==5555 → ILivingRoomRpc.queryUserIdsByRoomId(roomId, appId)       (MessageHandlerImpl.java:36-46)
   │     → live-provider SCAN Redis Set livingRoomUserEnter:{roomId}:{appId}  (livingRoomServiceImpl.java:174-183)
   └─ 为每个 userId 造 ImMsgBodyDto{userId, appId, bizCode:5555, data} → ImRouterRpc.batchSendMsg  (:47-57)
router ImRouterServiceImpl.batchSendMsg                                       (ImRouterServiceImpl.java:60-89)
   ├─ 逐个 userId 读 im:bind:ip:{userId}{appId} 得到节点 ip
   ├─ 按 ip 分组（一批用户发往同一节点）
   ├─ RpcContext.getContext().set("IP", ip)                                    (:80)
   └─ ImRouterHandlerRpc.batchRouterMsg(该节点那批 userId)                       (:84)
Dubbo 自定义 Cluster: imRouter → ImRouterClusterInvoker.doInvoke                (ImRouterClusterInvoker.java:30-50)
   └─ 从 RpcContext 取 "IP"，在 Invoker 列表里按 host:port 全等过滤 → matchInvoker.invoke
目标 IM 节点 ImRouterHandlerRpcImpl.batchRouterMsg → ImRouterHandlerServerImpl.onReceive  (:26-29 / :31-38)
   └─ ChannelHandlerContextCache.get(userId).writeAndFlush(ImMsg code=1003)   (ImRouterHandlerServerImpl.java:41-51)
```
注意整条下行链路**没有按 appId 隔离本地 map**，且 router 的 `RpcContext.put("IP")` 是 ThreadLocal，Dubbo 异步/线程池场景下会失效（这里是同步调用，暂时能用）。

**B. 送礼通知（5556/5557）**

gift-provider 的 `SendGiftConsumer` 消费送礼消息 → 扣款 → 造 `ImMsgBodyDto{bizCode=5556/5557, data=...}` → `ImRouterRpc.sendMsg`（`SendGiftConsumer.java:72-90`）。成功时 `userId` 设为**收礼人**（`:78`）、失败时设为送礼人；注释 `//TODO 礼物特效全部可见` 说明当前只有单个用户能收到，**房间内其他观众看不到礼物特效**。

**C. 上线/下线事件（对房间 Set 的维护）**

- 上线：登录成功 → `im_online_topic`（`ImLoginMsgHandlerImpl.java` 定义 `:91-106`，调用点 `:136`）→ `LivingRoomOnlineConsumer`（`live-app-live-provider/.../Consumer/LivingRoomOnlineConsumer.java:40-48`）→ `userEnterLivingRoom` → `SADD livingRoomUserEnter:{roomId}:{appId} userId` + 12h TTL。
- 下线：**`im_offline_topic` 从未被生产**（`ImLogoutMsgHandlerImpl.sendMqMsg` 是死方法，`handle` 里没调用），所以 `LivingRoomOfflineConsumer` 不会触发，`userLeaveLivingRoom` 永不执行 → 房间 Set 里的用户只能靠 12h TTL 自然消失（期间广播会发给已离线用户，被 router 丢/抛异常）。

---

## 8. 面试深挖点（3-5 条，每条一句话说追问方向）

1. **线程模型**：「boss/worker 各开了多少线程？为什么 `new NioEventLoopGroup()` 默认是 2×CPU？pipeline 里 encoder/decoder/handler 为什么按这个顺序加？出站为什么反向走？」→ 追问：登录里做 Dubbo/Redis/MQ 调用会不会阻塞 EventLoop、怎么改成业务线程池。
2. **协议设计**：「为什么自己写 `ByteToMessageDecoder` 而不用 `LengthFieldBasedFrameDecoder`？怎么处理 TCP 粘包/半包？`readableBytes()<len` 时为什么要 `close()`？magic=18673 的作用？」→ 追问：WS 上为什么又变成 JSON 文本帧、magic/len 还有没有意义、`byte[]` body 序列化成了什么。
3. **分发机制**：「`ImHandlerFactoryImpl` 为什么用 static `HashMap` + `InitializingBean` 注册？handler 是单例吗、线程安全吗？新增一种消息要改哪几处？为什么 `handlerMap.get(code)==null` 直接抛异常而不是回错误包？」→ 追问：能否用 `@PostConstruct`/`Map<Integer, SimpleHandler>` 自动注入、Netty handler 的 `@Sharable` 语义。
4. **ACK 闭环**：「msgId 什么时候生成？5s 延迟消息 + Redis Hash 计数怎么配合？重发几次？客户端 ACK 是哪个 handler 处理的？」→ 追问：重发时 msgId 会不会变、客户端怎么幂等、消息发出前用户断线怎么办（离线消息）、为什么不用延迟队列/Redis ZSet 做超时扫描。
5. **在线状态与路由**：「为什么本地存 ctx、Redis 还要存 ip:port？一次下行怎么从 100 台 IM 节点里精确找到用户所在的那台？」→ 追问：`im:bind:ip:` 的 TTL 为什么登录 60s、心跳 300s、进程挂了谁来清、旧的 `ChannelHandlerContextCache` 条目怎么回收。

---

## 9. 薄弱处 / 经不起追问的地方（5 条，均有代码证据）

1. **TCP 链路整体没落地/不可用**：`ImMsgDecoder` 在 `decode` 末尾无条件 `channelHandlerContext.close()`（`common/ImMsgDecoder.java:48`），半包也直接 close（`:34-37`）→ 收到第一条消息即断连；`TcpImCoreServerStater` 没有 `@Component`（`stater/TcpImCoreServerStater.java:26`）→ 根本不会启动；`TcpImCoreServerHandler` 无 `@Sharable`（`handler/Tcp/TcpImCoreServerHandler.java:21`）→ 多连接必抛 `ChannelPipelineException`。面试若说“我实现了 TCP + WebSocket 双协议”会被第一问打穿。
2. **在线状态 key 顺序不一致 + 清理不闭环**：写 `im:bind:ip:` 用 `userId+appId`（`ImLoginMsgHandlerImpl.java:132`），TCP `channelInactive` 删 `appId+userId`（`TcpImCoreServerHandler.java:47`），`isOnline` 读 `appId+userId`（`ImOnlineServerImpl.java:30`）→ 在线判断恒 false；WS 异常断线走 `logoutHandler` 既不删本地 map 也不删 Redis（`ImLogoutMsgHandlerImpl.java:66-79`）→ 泄漏 + 脏绑定，全靠 60s/300s TTL 掩盖。
3. **重复登录无互踢、且可能反向误删**：`ChannelHandlerContextCache.put` 直接覆盖（`ChannelHandlerContextCache.java:36-38`），旧连接无通知；旧连接随后显式登出会 `remove(userId)`（`ImLogoutMsgHandlerImpl.java:58`）删掉新连接的 ctx；map key 只有 userId、没有 appId，多业务线会串号。
4. **ACK 重发链路实际没闭环**：`AckImMsgHandlerImpl` 没有 `@Component`（`handler/Impl/AckImMsgHandlerImpl.java:18`）而工厂用 `getBean` 注册（`ImHandlerFactoryImpl.java:45`）→ 启动即失败；`ImAckConsumer` 也没有 `@Component`（`Consumer/ImAckConsumer.java:27`）→ 消费者不会启动；即使启动，`:47` 对 `byte[]` 调 `toString()` 拿到 `[B@...` 不是 JSON；重发时 `sendMsgToClient` 会重新生成 UUID msgId（`ImRouterHandlerServerImpl.java:45`），与 ACK 计数的 msgId 不一致；离线/无 ctx 时直接丢消息（`:40-51` 返回 false 且不落库）→ 无离线消息、无去重。
5. **业务逻辑全跑在 Netty EventLoop 上 + 没有心跳超时治理**：登录/握手里同步调 Dubbo（`ImLoginMsgHandlerImpl.java:75`、`WsSharkHandler.java:74`）、Redis、RocketMQ（`ImSimpleMsgHandlerImpl.java:44`）；全仓没有 `IdleStateHandler`/心跳巡检任务，`im:heartbeat:` 只写不清连接，僵尸连接与慢 RPC 都会互相拖死；另外 `WsSharkHandler.webSocketServerHandshaker` 是单例字段（`WsSharkHandler.java:43`），多个连接握手/关闭时互相覆盖，`token.substring(indexOf("%")+1)` 也依赖 token 含 `%`（`:76`）。

> 补充（不算在 5 条内，但面试常被顺带问）：`mq-starter` 的 `AutoConfiguration.imports` 写的是 `org.example.mq.starter.*` / `RocketMQProducerConfig`，而源码是 `com.example.mqstarter.*` / `RocketMqProducerConfig`（`live-app-framework/mq-starter/src/main/resources/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports:1-3`）→ 按当前快照 MQ 的自动装配存疑，`@Resource MQProducer` 可能注入失败；这也解释了为什么本文多处要标注「当前仓库快照跑不起来，需外部配置/依赖」。

---

## 10. 常量/数字速记（面试报参数用）

| 项 | 值 | 出处 |
|---|---|---|
| 协议 magic | `18673`（0x48F1） | `ImConstants.java:13` |
| 协议头长度 | `2 + 4 + 4 = 10` B | `ImMsgDecoder.java:20` |
| 消息 code | 1000/1001/1002/1003/1004/1005 | `ImCodeEnum.java:10-15` |
| 业务 bizCode | 5555/5556/5557/5558/5559 | `ImMsgBizCodeEnum.java:11-15` |
| appId | `10001`（LIVE_BIZ） | `AppIdEnum.java:10` |
| 心跳常量 | 客户端间隔 30s，Redis 清理阈值 60s | `ImConstants.java:25`、`ImHeartBeatMsgHandlerImpl.java:73` |
| 心跳 ZSet 分片 | `userId % 10000` | `ImConstants.java:17,21` |
| 在线绑定 TTL | 登录 60s / 心跳续 300s | `ImLoginMsgHandlerImpl.java:134`、`ImHeartBeatMsgHandlerImpl.java:57` |
| ACK Hash 分片 | `userId % 100 + ":" + appId` | `IMsgAckCheckServiceImpl.java:35,40,64` |
| ACK 延迟等级 | RocketMQ `delayTimeLevel(2)` = 5s | `IMsgAckCheckServiceImpl.java:52` |
| ACK 最多发送 | 2 次（1 次重发），第 10s 清尾 | `ImAckConsumer.java:53-60` |
| token TTL | 5 分钟（Redis） | `ImTokenServerImpl.java:26` |
| WS 端口 / TCP 端口 | 8086 / 8085（api 硬编码，推断自 `qiyu.im.ws.port`） | `ImServerImpl.java:47-48` |
| HTTP 聚合上限 | `HttpObjectAggregator(8192)` = 8KB | `WsImCoreServerStater.java:66` |
| rocketmq topic | `live_app_im_biz_msg_topic` / `live_app_im_ack_msg_topic` / `im_online_topic` / `im_offline_topic` | `ImCoreServerProviderTopicNames.java:13,18,23,28` |
| 房间用户 Set | `livingRoomUserEnter:{roomId}:{appId}`，TTL 12h | `LivingRoomRedisKey.java:12`、`livingRoomServiceImpl.java:65` |
