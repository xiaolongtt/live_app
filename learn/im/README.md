# Phase 1：IM 长连接学习包（Netty）

> 目标：7 天后你能**不看代码**画出「一条弹幕从用户 A 到用户 B」的完整链路，讲清 6 个消息码、3 个 Redis key、1 个 ACK 闭环，并能亲手跑出多连接压测数据。
> 方法：**读代码 → 跑实验室 → 画图 → 讲 2 分钟**，四步缺一不可。

## 学习包组成

| 文件 | 用途 |
|---|---|
| `README.md`（本文件） | 7 天计划、实验室用法、验收清单、面试卡片模板 |
| `01-阅读路线.md` | 6 个站点：精读哪些文件/行、必须回答的问题、动手实验、产出 |
| `02-时序图.md` | 5 张时序图 + 帧格式示例 + 常量速查 + 1 分钟口述稿 |
| `03-自测题.md` | 30 道自测题（附答案要点），每天结束自测 |
| `ws_lab.py` | 可运行的 WebSocket 实验室（mock 服务器 / 单客户端 / 压测），纯标准库 |

---

## 0. 30 秒跑起来

```powershell
# 终端 1：启动 mock IM 服务器（模拟 Java 端：握手即登录、心跳回包、弹幕广播、5s ACK 重发）
python learn/im/ws_lab.py serve --port 18086

# 终端 2：单客户端（发弹幕 + 自动心跳 + 自动回 ACK）
python learn/im/ws_lab.py client --url ws://127.0.0.1:18086 `
    --token "test-token%10001" --user-id 1001 --room-id 10001 `
    --send "hello-im" --send-interval 4 --heartbeat 3 --duration 10

# 终端 3：再开一个客户端（同房间），观察两个终端互相收到弹幕
python learn/im/ws_lab.py client --url ws://127.0.0.1:18086 `
    --token "test-token%10001" --user-id 1002 --room-id 10001 --duration 10

# 压测：100 连接、20/s 建立速率、持续 10s
python learn/im/ws_lab.py load --url ws://127.0.0.1:18086 `
    --token "test-token%10001" --user-id 5000 --room-id 20001 `
    --users 100 --rate 20 --duration 10 --heartbeat 5

# 观察 ACK 重发：客户端不回 ACK，5 秒后服务器会重发同一条消息（msgId 不变）
python learn/im/ws_lab.py client --url ws://127.0.0.1:18086 `
    --token "test-token%10001" --user-id 1003 --room-id 10001 `
    --send "no-ack" --no-ack --duration 9
```

Windows 控制台中文乱码时先执行：

```powershell
$env:PYTHONIOENCODING='utf-8'
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
```

> `ws_lab.py` 的 mock 服务器**故意和 Java 端保持同样的协议**（帧头 `magic/len/code/body`、code 1001~1005、bizCode 5555、握手路径 `/{token}/{userId}/1001/{roomId}`）。你先在 Python 里把协议跑熟，再对照 Java 代码，会快很多。

---

## 1. 7 天计划

| 天 | 主题 | 读（见 `01-阅读路线.md`） | 动手 | 产出 |
|---|---|---|---|---|
| D1 | 协议 + 启动 + pipeline | 站点 1、2 | 跑 mock + client；用 Wireshark/F12 看一帧 | 手画协议头 + pipeline 顺序图 |
| D2 | 消息分发 + 登录 | 站点 3 前半 | 改 `ws_lab.py`：把 magic 改成错误值，观察服务端关闭连接 | 6 个 code → handler 的映射表 |
| D3 | 心跳 + 在线状态 | 站点 3 后半、4 | 用 `--heartbeat 1` 跑 2 分钟，数 Redis key 变化（mock 日志里加打印） | 本地 map / Redis 三个 key 的对照表 |
| D4 | 下行路由 | 站点 5 | 跑 `load`；读 router 三个类 | 下行 8 跳时序图（含 Dubbo Cluster） |
| D5 | ACK + 可靠性 | 站点 6 | `--no-ack` 观察重发；断网/杀进程观察重连 | ACK 时序图 + “不丢/不重”缺口清单 |
| D6 | 修代码 | 修复清单（README 第 6 节） | 修 3 个断点（Ack handler / key 拼法 / 消费者注册） | 一个能启动、能收发的 IM 服务 |
| D7 | 复述 + 自测 | `03-自测题.md` | 录音讲 3 分钟；做完 30 题 | 面试卡片（见第 5 节） |

---

## 2. 每天怎么学（四步法）

1. **读**：只看当天站点的文件，边读边在 `01-阅读路线.md` 的问题后面写答案（写不出来就是没读懂）。
2. **跑**：用 `ws_lab.py` 复现当天行为；改一个参数（magic、code、心跳间隔、房间号）观察差异。
3. **画**：不看书，凭记忆画时序/状态图，再和 `02-时序图.md` 对答案。
4. **讲**：对着手机录音讲 2 分钟，回听卡壳处 → 回代码补。

---

## 3. 联调真实 Java 服务（可选，D6 之后）

前置：MySQL + Redis + Nacos + RocketMQ 起来，im-core-server 能启动（需要修 D6 的最小集）。

1. 登录拿 Cookie（`live_token`），调 `POST /im/getConfig`：
   ```json
   { "token": "<UUID%10001>", "wsImServerAddress": "127.0.0.1:8086", "tcpImServerAddress": "127.0.0.1:8085" }
   ```
2. 用拿到的 token 连：`ws://127.0.0.1:8086/{token}/{userId}/1001/{roomId}`。
3. 用实验室联网：
   ```powershell
   python learn/im/ws_lab.py client --url ws://127.0.0.1:8086 `
       --token "<从 /im/getConfig 复制>" --user-id <你的userId> --room-id <roomId> `
       --send "hi" --heartbeat 30 --duration 30
   ```

**真实联调 4 个坑**：
- token 格式是 `UUID%appId`，服务端用 `substring(indexOf("%"))` 取 appId；**不要把 `%` URL 编码成 `%25`**，否则 appId 解析错、登录失败（这是协议设计缺陷，值得记进面试卡片）。
- 端口：API 里硬编码 ws=8086、tcp=8085（`ImServerImpl`），但 Netty 实际监听由 `${qiyu.im.ws.port}` 决定，启动前先对齐。
- 服务端强依赖启动参数 `DUBBO_IP_TO_REGISTRY` / `DUBBO_PORT_TO_REGISTRY`，缺了直接启动失败。
- 没修 `AckImMsgHandlerImpl` 的 `@Component` 之前，im-core-server **起不来**（工厂 `getBean` 会抛 `NoSuchBeanDefinitionException`）。

---

## 4. 验收清单（D7 逐项打勾）

- [ ] 能不看代码写出协议头 4 个字段和长度（2+4+4=10 字节）
- [ ] 能写出 6 个消息码及其含义（1000~1005）
- [ ] 能画出握手即登录的完整流程（URI 解析 → token 校验 → 本地 map → Redis 绑定 → MQ 上线事件 → 回包）
- [ ] 能解释 `im:bind:ip:`、`im:heartbeat:`、`im:msg:ack:` 三个 key 的结构、TTL、读写方
- [ ] 能画出下行 8 跳（msg-provider 消费 → 房间成员 → router 查绑定 → ClusterInvoker 选址 → 目标节点 writeAndFlush）
- [ ] 能解释 ACK 为什么用 RocketMQ 延迟消息、为什么最多重发 1 次、重发时 msgId 的 bug
- [ ] 能说出至少 5 个“经不起追问”的点及修法（README 第 6 节）
- [ ] `ws_lab.py load` 跑出 ≥100 连接、连接成功率 100%
- [ ] 能对着录音讲 3 分钟不卡壳

---

## 5. 面试卡片模板（D7 填完）

```
【IM 长连接】30 秒：Netty WS 长连接服务，自定义二进制/JSON 帧协议，
登录握手即鉴权、心跳保活、房间广播、在线绑定 Redis、下行按 ip:port 精确路由。

深挖 3 点：
1. 线程模型：boss/worker 默认 2×CPU，业务（Dubbo/Redis/MQ）跑在 EventLoop 上的问题与线程池隔离
2. 在线状态：本地 ConcurrentHashMap + Redis im:bind:ip: 双写，TTL 60s→300s，节点宕机收敛
3. 下行路由：消息按房间成员→在线绑定→节点分组三层归约，自定义 Dubbo ClusterInvoker 精确选址

坑 2 个：
1. im:bind:ip: key 拼法三处不一致 → isOnline 恒 false、断连删不掉
2. ACK 链路未闭环（handler/consumer 没注册 Bean）+ 重发重新生成 msgId

数字：magic=18673，头 10 字节，心跳 30s，绑定 TTL 60s/300s，ACK delayLevel=2（5s），
      房间成员 Set TTL 12h，ws 端口 8086 / tcp 8085，appId=10001，bizCode 5555 聊天。
```

---

## 6. 已知坑速查（修代码时按这个表）

| # | 位置 | 现象 | 修法 |
|---|---|---|---|
| 1 | `AckImMsgHandlerImpl` 无 `@Component` | im-core-server 启动 `NoSuchBeanDefinitionException` | 加 `@Component` |
| 2 | `ImMsgDecoder` 末尾无条件 `close()` | TCP 收到第一条消息即断连 | 去掉；或改用 `LengthFieldBasedFrameDecoder` |
| 3 | `TcpImCoreServerStater` 无 `@Configuration` | TCP 服务不启动（死代码） | 想讲双协议就修，不想讲就删 |
| 4 | `im:bind:ip:` 三处拼法不一致（写 user+app，删/读 app+user） | `isOnline` 恒 false、断连删不掉 | 统一抽 `buildBindKey(appId,userId)` |
| 5 | `im_offline_topic` 从未生产（`sendMqMsg` 是死方法） | 房间成员集合只靠 12h TTL | 在 `channelInactive` 里发下线事件 |
| 6 | `ImAckConsumer` / `ImMsgConsumer` / 礼物消费者无 `@Component` | 消费链路不启动 | 加注解 + 修 mq-starter imports 包名 |
| 7 | 登录做 Dubbo/Redis/MQ 同步调用 | 阻塞 EventLoop，一个慢 RPC 拖全部连接 | 业务线程池 / `DefaultEventExecutorGroup` |
| 8 | 无 `IdleStateHandler` | 僵尸连接无法及时发现 | 加读空闲 90s 关闭 |
| 9 | `WsSharkHandler.webSocketServerHandshaker` 是单例字段 | 并发握手互相覆盖 | 改成局部变量 |
| 10 | 重复登录直接覆盖 map，旧连接可反向 `remove` | 顶号后消息丢 | key 加 deviceId + 条件删除 |
