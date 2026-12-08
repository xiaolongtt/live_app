# 直播间福袋与红包

主播可以在本人正在直播的房间发布活动。观众使用 `live_token` 参与，每场活动每人只有一次报名或领取机会。奖励以整数活动积分记入独立账户，并生成领取流水。活动发布后按自己的截止时间结算。

- `LUCKY_BAG` 是定时福袋。观众截止前报名，服务按截止时间自动抽取不重复的中奖用户，最多抽取发布时设定的份数。总积分按设定份数分配，余数分给部分名额。报名人数少于份数时，未发额度保留在活动记录里。
- `RED_PACKET` 是即时红包。活动发布后即可抢领。每份至少 1 积分，领取金额随机，最后一份收到剩余积分。重复抢领会返回原金额。

## HTTP 接口

接口位于 Java API 服务，统一前缀 `/livingRoom/rewards`。发布时间、截止时间和流水时间使用 Unix 毫秒时间戳。

| 请求 | 用途 |
|---|---|
| `POST /livingRoom/rewards` | 主播创建活动，返回 `data.activityId` |
| `POST /livingRoom/rewards/{activityId}/join` | 报名福袋，重复报名仍返回成功 |
| `POST /livingRoom/rewards/{activityId}/claim` | 抢红包，返回 `data.points` |
| `GET /livingRoom/rewards?roomId=123` | 查看房间最近发布的 20 个活动 |
| `GET /livingRoom/rewards/{activityId}` | 查看活动状态、本人的参与和获奖结果 |
| `GET /livingRoom/rewards/wallet?page=1` | 查询本人积分余额和领取流水，每页 20 条 |

创建请求示例，每个活动用 `type` 选择玩法。

```json
{
  "roomId": 123,
  "type": "LUCKY_BAG",
  "totalPoints": 100,
  "shares": 5,
  "durationSeconds": 60
}
```

`shares` 和 `durationSeconds` 必须大于零，`totalPoints` 至少等于 `shares`。福袋截止后显示 `PENDING_DRAW`，开奖完毕切换至 `FINISHED`。抢完的红包显示 `FINISHED`，到期仍有剩余的红包显示 `EXPIRED`。

## 数据库与服务

在 `t_living_room` 所在的 MySQL 库内执行 [room-rewards.sql](src/main/resources/sql/room-rewards.sql)。脚本只创建活动、参与流水和活动积分账户三张表。

直播服务启动入口为 `org.example.living.provider.LivingRoomProviderApplication`。在 IDE 的运行配置中为这个模块单独提供以下 Spring Boot 配置。

| 配置项 | 取值 |
|---|---|
| `spring.datasource.url`、`spring.datasource.username`、`spring.datasource.password` | `t_living_room` 和活动表所在的 MySQL 库及连接账户 |
| `spring.data.redis.host`、`spring.data.redis.port` | 直播间服务使用的 Redis 地址和端口 |
| `dubbo.registry.address` | 与 API 服务使用相同的 Dubbo 注册中心地址 |
| `dubbo.protocol.port` | 本机可用的 Dubbo 端口，同机启动多个服务时分别配置 |

登录态由现有账户服务提供 `live_token`。开奖任务由直播服务调度，并通过数据库事务和活动行锁保证多个实例只结算一次。
