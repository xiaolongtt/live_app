#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IM 长连接学习实验室（纯标准库，无需 pip install）

对齐 live-app-im-core-server 的真实协议：

  握手路径 : /{token}/{userId}/1001/{roomId}      (1001 = 直播间登录)
  文本帧   : {"magic":18673,"len":<body字节数>,"code":<1000~1005>,"body":"<JSON字符串>"}
  code     : 1000 WS_FIRST_MSG / 1001 IM_LOGIN / 1002 IM_LOGOUT
             1003 IM_MSG_BODY / 1004 IM_HEARTBEAT / 1005 IM_ACK_MSG
  body     : ImMsgBodyDto {msgId, appId, userId, token, bizCode, data}
  bizCode  : 5555 直播间聊天 / 5556 送礼成功 / 5557 送礼失败 / 5558 PK送礼 / 5559 PK连线

三个子命令：
  serve   启动最小 IM 服务器（模拟 Java 端：握手即登录、心跳回包、弹幕广播、5s ACK 重发）
  client  连接服务器：自动心跳、发弹幕、打印每一帧、自动回 ACK
  load    并发连接压测：连接成功率 / 收帧数 / 错误统计

示例：
  python learn/im/ws_lab.py serve --port 18086
  python learn/im/ws_lab.py client --url ws://127.0.0.1:18086 --token "test-token%10001" \
         --user-id 1001 --room-id 10001 --send "hello" --send-interval 3
  python learn/im/ws_lab.py load --url ws://127.0.0.1:18086 --token "test-token%10001" \
         --users 100 --rate 20 --duration 10
"""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import random
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Optional

# ---------------------------------------------------------------- 协议常量
MAGIC = 18673                 # ImConstants.DEFAULT_MAGIC_NUMBER
CODE_FIRST_MSG = 1000
CODE_LOGIN = 1001
CODE_LOGOUT = 1002
CODE_MSG_BODY = 1003
CODE_HEARTBEAT = 1004
CODE_ACK = 1005
BIZ_CHAT = 5555
BIZ_GIFT_OK = 5556
BIZ_GIFT_FAIL = 5557
APP_ID_LIVE = 10001           # AppIdEnum.LIVE_BIZ
ACK_DELAY_SECONDS = 5         # RocketMQ delayLevel=2
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# ---------------------------------------------------------------- 小工具
if sys.platform == "win32":          # Windows 控制台默认 GBK，强制用 UTF-8 输出
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        import ctypes
        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
    except Exception:
        pass


def now() -> str:
    return time.strftime("%H:%M:%S")


def log(tag: str, msg: str) -> None:
    print(f"[{now()}][{tag:<6}] {msg}", flush=True)


def short(s: str, n: int = 90) -> str:
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[:n] + "..."


def parse_ws_url(url: str):
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("ws", ""):
        raise SystemExit(f"只支持 ws:// 地址，收到: {url}")
    return u.hostname or "127.0.0.1", u.port or 80


# ---------------------------------------------------------------- WebSocket 帧
async def ws_read_frame(reader: asyncio.StreamReader):
    """读一帧，返回 (opcode, payload_bytes)。客户端帧带掩码，服务端帧不带。"""
    head = await reader.readexactly(2)
    b1, b2 = head[0], head[1]
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = int.from_bytes(await reader.readexactly(2), "big")
    elif length == 127:
        length = int.from_bytes(await reader.readexactly(8), "big")
    mask_key = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length)
    if masked:
        payload = bytes(payload[i] ^ mask_key[i % 4] for i in range(len(payload)))
    return opcode, payload


def ws_build_frame(opcode: int, payload: bytes, mask: bool = False) -> bytes:
    b1 = 0x80 | opcode
    n = len(payload)
    masked_bit = 0x80 if mask else 0
    if n < 126:
        header = bytes([b1, n | masked_bit])
    elif n < 65536:
        header = bytes([b1, 126 | masked_bit]) + n.to_bytes(2, "big")
    else:
        header = bytes([b1, 127 | masked_bit]) + n.to_bytes(8, "big")
    if not mask:
        return header + payload
    key = os.urandom(4)
    body = bytes(payload[i] ^ key[i % 4] for i in range(n))
    return header + key + body


async def ws_send_text(writer: asyncio.StreamWriter, text: str, mask: bool) -> None:
    writer.write(ws_build_frame(0x1, text.encode("utf-8"), mask=mask))
    await writer.drain()


async def ws_client_handshake(host: str, port: int, path: str):
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    )
    writer.write(req.encode())
    await writer.drain()

    status = await reader.readline()
    if b"101" not in status:
        raise RuntimeError(f"握手失败: {status.decode(errors='replace').strip()}")
    while True:
        line = await reader.readline()
        if line in (b"\r\n", b"\n", b""):
            break
    return reader, writer


# ---------------------------------------------------------------- 报文构造 / 解析
def build_immsg(code: int, body: dict) -> str:
    body_str = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(
        {"magic": MAGIC, "len": len(body_str.encode("utf-8")), "code": code, "body": body_str},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def parse_immsg(text: str) -> tuple[int, dict, str]:
    """解析服务端/客户端帧，返回 (code, body_dict, 原始 body 字符串)。"""
    frame = json.loads(text)
    code = int(frame.get("code", -1))
    magic = int(frame.get("magic", -1))
    body_str = frame.get("body") or "{}"
    if magic != MAGIC:
        log("warn", f"magic 不匹配: {magic} != {MAGIC}（真实服务端会直接关连接）")
    if int(frame.get("len", -1)) != len(body_str.encode("utf-8")):
        log("warn", "len 字段与 body 实际字节数不一致（协议自描述字段被写错了）")
    try:
        body = json.loads(body_str)
    except json.JSONDecodeError:
        body = {"_raw": body_str}
    return code, body, body_str


CODE_NAME = {
    CODE_FIRST_MSG: "WS_FIRST_MSG",
    CODE_LOGIN: "IM_LOGIN",
    CODE_LOGOUT: "IM_LOGOUT",
    CODE_MSG_BODY: "IM_MSG_BODY",
    CODE_HEARTBEAT: "IM_HEARTBEAT",
    CODE_ACK: "IM_ACK_MSG",
}
BIZ_NAME = {
    BIZ_CHAT: "直播间聊天",
    BIZ_GIFT_OK: "送礼成功",
    BIZ_GIFT_FAIL: "送礼失败",
}


def describe(code: int, body: dict) -> str:
    name = CODE_NAME.get(code, f"UNKNOWN({code})")
    if code == CODE_MSG_BODY:
        biz = body.get("bizCode", -1)
        biz_name = BIZ_NAME.get(biz, str(biz))
        data = body.get("data")
        content = ""
        try:
            content = json.loads(data).get("content", "") if isinstance(data, str) else ""
        except Exception:
            pass
        return f"{name} bizCode={biz}({biz_name}) toUser={body.get('userId')} msgId={str(body.get('msgId'))[:8]} content={content!r}"
    if code == CODE_ACK:
        return f"{name} msgId={str(body.get('msgId'))[:8]}"
    return f"{name} userId={body.get('userId')} appId={body.get('appId')} data={body.get('data')!r}"


# ================================================================ serve：最小 IM 服务器
@dataclass(eq=False)          # eq=False -> 用对象身份做 hash，才能放进 set
class ServerConn:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    user_id: int
    app_id: int
    room_id: Optional[int]
    peer: str
    alive: bool = True

    async def send_text(self, text: str) -> None:
        if not self.alive:
            return
        try:
            await ws_send_text(self.writer, text, mask=False)
        except (ConnectionError, asyncio.CancelledError):
            self.alive = False

    def close(self) -> None:
        self.alive = False
        try:
            self.writer.close()
        except Exception:
            pass


class MockImServer:
    """模拟 Java 端行为，重点对齐三件事：
    1) 握手成功即登录成功（对应 WsSharkHandler.handleHttpRequest）
    2) 1003 业务包按 bizCode=5555 广播给同房间所有连接（对应 msg-provider + router）
    3) 下行消息记 ACK，5s 未确认重发一次（对应 RocketMQ 延迟消息）
    """

    def __init__(self, host: str, port: int, verbose: bool = True):
        self.host = host
        self.port = port
        self.verbose = verbose
        self.rooms: dict[int, set[ServerConn]] = {}
        self.pending_ack: dict[str, dict] = {}
        self.sent_frames = 0
        self.recv_frames = 0

    # -- 生命周期
    async def run(self) -> None:
        server = await asyncio.start_server(self.handle, self.host, self.port)
        addrs = ", ".join(str(s.getsockname()) for s in server.sockets)
        log("serve", f"mock IM 服务已启动: {addrs}")
        log("serve", f"握手路径: ws://{self.host}:{self.port}/{{token}}/{{userId}}/1001/{{roomId}}")
        log("serve", "Ctrl+C 退出")
        async with server:
            await server.serve_forever()

    def logf(self, msg: str) -> None:
        if self.verbose:
            log("serve", msg)

    # -- 连接处理
    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        conn: Optional[ServerConn] = None
        try:
            # 1) 读 HTTP 握手请求
            try:
                request_line = await reader.readline()
            except Exception:
                return
            headers = {}
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                k, _, v = line.decode("latin1").partition(":")
                headers[k.strip().lower()] = v.strip()

            parts = request_line.decode("latin1").split(" ")
            if len(parts) < 2:
                return
            path = parts[1]
            q = path.split("/")           # 与 Java 的 uri.split("/") 对齐
            # 路径必须以 /{token}/{userId}/1001/{roomId} 的形式提供
            if len(q) < 5 or q[2] == "":
                log("serve", f"非法路径 {path!r}，期望 /{{token}}/{{userId}}/1001/{{roomId}}")
                writer.close()
                return
            token = q[1]
            user_id = int(q[2])
            code = int(q[3])
            room_id = int(q[4]) if code == CODE_LOGIN else None
            app_id = APP_ID_LIVE
            if "%" in token:
                try:
                    app_id = int(token.rsplit("%", 1)[1])
                except ValueError:
                    log("warn", f"token 里的 appId 解析失败: {token!r}（真实服务端 substring(indexOf('%')) 同理）")

            # 2) 完成 WS 握手
            key = headers.get("sec-websocket-key")
            if not key:
                writer.close()
                return
            accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
            writer.write(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode()
            )
            await writer.drain()

            conn = ServerConn(reader, writer, user_id, app_id, room_id, f"{peer}")
            if room_id is not None:
                self.rooms.setdefault(room_id, set()).add(conn)
                self.logf(f"用户 {user_id} 进入房间 {room_id}（房间在线 {len(self.rooms[room_id])} 人）")

            # 3) 握手即登录：下行 1001 成功包（对应 ImLoginMsgHandlerImpl.loginSuccessHandler）
            await conn.send_text(build_immsg(CODE_LOGIN, {"appId": APP_ID_LIVE, "userId": user_id, "data": "success"}))
            self.sent_frames += 1
            self.logf(f"[login] 用户 {user_id} 握手登录成功 appId={app_id} roomId={room_id}")

            # 4) 读帧循环
            while True:
                opcode, payload = await ws_read_frame(reader)
                if opcode == 0x8:          # close
                    self.logf(f"用户 {user_id} 断开连接")
                    break
                if opcode == 0x9:          # ping -> pong
                    writer.write(ws_build_frame(0xA, payload, mask=False))
                    await writer.drain()
                    continue
                if opcode != 0x1:
                    continue
                self.recv_frames += 1
                text = payload.decode("utf-8", errors="replace")
                await self.on_frame(conn, text)
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        except Exception as exc:  # noqa: BLE001
            log("error", f"连接异常: {exc!r}")
        finally:
            # 清理：等价于 Java 的 channelInactive + 房间成员 SREM
            if conn is not None:
                if conn.room_id is not None:
                    self.rooms.get(conn.room_id, set()).discard(conn)
                self.logf(f"用户 {conn.user_id} 下线，房间在线 {len(self.rooms.get(conn.room_id or -1, []))} 人")
            try:
                writer.close()
            except Exception:
                pass

    async def on_frame(self, conn: ServerConn, text: str) -> None:
        self.logf(f"[recv] {short(text)}")
        try:
            code, body, _ = parse_immsg(text)
        except Exception as exc:  # noqa: BLE001
            log("error", f"帧解析失败: {exc!r} raw={short(text)}")
            return

        if code == CODE_HEARTBEAT:
            await conn.send_text(
                build_immsg(CODE_HEARTBEAT, {"userId": conn.user_id, "appId": conn.app_id, "data": "success"})
            )
            self.sent_frames += 1
            self.logf(f"[heartbeat] 用户 {conn.user_id} 心跳，已回包")
            return

        if code == CODE_ACK:
            msg_id = str(body.get("msgId", ""))
            if msg_id in self.pending_ack:
                del self.pending_ack[msg_id]
                self.logf(f"[ack] 收到用户 {conn.user_id} 对 msgId={msg_id[:8]} 的确认，停止重发")
            return

        if code == CODE_LOGIN:
            await conn.send_text(
                build_immsg(CODE_LOGIN, {"appId": APP_ID_LIVE, "userId": conn.user_id, "data": "success"})
            )
            self.sent_frames += 1
            return

        if code == CODE_LOGOUT:
            await conn.send_text(
                build_immsg(CODE_LOGOUT, {"userId": conn.user_id, "appId": conn.app_id, "data": "success"})
            )
            self.sent_frames += 1
            return

        if code == CODE_MSG_BODY:
            biz = int(body.get("bizCode", -1))
            data = body.get("data") or "{}"
            # 等价于 msg-provider 的 MessageHandlerImpl：bizCode=5555 -> 查房间成员 -> 逐个下发
            if biz == BIZ_CHAT and conn.room_id is not None:
                members = list(self.rooms.get(conn.room_id, set()))
                self.logf(f"[broadcast] 房间 {conn.room_id} 有 {len(members)} 人，广播这条弹幕")
                for member in members:
                    msg_id = uuid_hex()
                    frame = build_immsg(
                        CODE_MSG_BODY,
                        {
                            "msgId": msg_id,
                            "appId": conn.app_id,
                            "userId": member.user_id,   # 收件人
                            "bizCode": BIZ_CHAT,
                            "data": data,
                        },
                    )
                    await member.send_text(frame)
                    self.sent_frames += 1
                    self.pending_ack[msg_id] = {"conn": member, "frame": frame, "attempts": 1}
                    asyncio.create_task(self.ack_watchdog(msg_id))
            else:
                self.logf(f"[biz] 收到 bizCode={biz}（mock 只处理 5555 聊天广播）")
            return

        self.logf(f"[biz] 未处理的 code={code}")

    async def ack_watchdog(self, msg_id: str) -> None:
        """模拟 5s 延迟消息：未收到 ACK 就重发一次。
        注意：真实 Java 代码重发时会重新生成 msgId（可对比体会这个 bug）。
        """
        await asyncio.sleep(ACK_DELAY_SECONDS)
        info = self.pending_ack.get(msg_id)
        if not info:
            return
        if info["attempts"] < 2:
            info["attempts"] += 1
            log("serve", f"[ack-timeout] msgId={msg_id[:8]} {ACK_DELAY_SECONDS}s 未确认，重发一次")
            await info["conn"].send_text(info["frame"])
            self.sent_frames += 1
            asyncio.create_task(self.ack_watchdog(msg_id))
        else:
            self.pending_ack.pop(msg_id, None)
            log("serve", f"[ack-giveup] msgId={msg_id[:8]} 已重发 1 次仍无 ACK，放弃（对应 Java 的 ackTimes>=2 分支）")


def uuid_hex() -> str:
    return base64.b16encode(os.urandom(16)).decode().lower()


# ================================================================ client：单连接客户端
@dataclass
class ClientStats:
    frames: int = 0
    by_code: dict = field(default_factory=dict)
    errors: int = 0


async def client_run(args, stats: ClientStats, name: str = "client") -> None:
    host, port = parse_ws_url(args.url)
    path = f"/{args.token}/{args.user_id}/1001/{args.room_id}"
    reader, writer = await ws_client_handshake(host, port, path)
    log(name, f"握手成功 -> {args.url}{path}")

    stop = asyncio.Event()

    async def reader_task() -> None:
        try:
            while True:
                opcode, payload = await ws_read_frame(reader)
                if opcode == 0x8:
                    log(name, "服务端关闭连接")
                    stop.set()
                    return
                if opcode == 0x9:
                    writer.write(ws_build_frame(0xA, payload, mask=True))
                    await writer.drain()
                    continue
                if opcode != 0x1:
                    continue
                stats.frames += 1
                text = payload.decode("utf-8", errors="replace")
                try:
                    code, body, _ = parse_immsg(text)
                except Exception as exc:  # noqa: BLE001
                    stats.errors += 1
                    log("error", f"帧解析失败: {exc!r} raw={short(text)}")
                    continue
                stats.by_code[code] = stats.by_code.get(code, 0) + 1
                log(name, f"[recv] {describe(code, body)}")
                # 客户端收到下行消息要回 ACK（对应 AckImMsgHandlerImpl）
                if code == CODE_MSG_BODY and body.get("msgId") and not getattr(args, "no_ack", False):
                    ack = build_immsg(
                        CODE_ACK,
                        {"msgId": body["msgId"], "userId": args.user_id, "appId": APP_ID_LIVE, "bizCode": CODE_ACK},
                    )
                    await ws_send_text(writer, ack, mask=True)
                    log(name, f"[send] ACK msgId={str(body['msgId'])[:8]}")
        except (asyncio.IncompleteReadError, ConnectionError):
            log(name, "连接断开")
            stop.set()

    async def heartbeat_task() -> None:
        while not stop.is_set():
            await asyncio.sleep(args.heartbeat)
            hb = build_immsg(
                CODE_HEARTBEAT,
                {"userId": args.user_id, "appId": APP_ID_LIVE, "token": args.token},
            )
            await ws_send_text(writer, hb, mask=True)
            log(name, f"[send] 心跳（间隔 {args.heartbeat}s）")

    async def send_danmaku(text: str) -> None:
        message = {
            "userId": args.user_id,
            "roomId": args.room_id,
            "senderName": f"user{args.user_id}",
            "senderAvtar": "",
            "type": 1,
            "content": text,
            "createTime": int(time.time() * 1000),
        }
        body = {
            "appId": APP_ID_LIVE,
            "userId": args.user_id,
            "bizCode": BIZ_CHAT,
            "data": json.dumps(message, ensure_ascii=False),
        }
        await ws_send_text(writer, build_immsg(CODE_MSG_BODY, body), mask=True)
        log(name, f"[send] 弹幕: {text!r}")

    async def danmaku_task() -> None:
        await asyncio.sleep(0.5)
        if not args.send:
            return
        await send_danmaku(args.send)
        while args.send_interval > 0 and not stop.is_set():
            await asyncio.sleep(args.send_interval)
            await send_danmaku(f"{args.send} #{random.randint(1, 9999)}")

    tasks = [
        asyncio.create_task(reader_task()),
        asyncio.create_task(heartbeat_task()),
        asyncio.create_task(danmaku_task()),
    ]
    try:
        if args.duration > 0:
            await asyncio.sleep(args.duration)
            stop.set()
        else:
            await stop.wait()
    finally:
        for t in tasks:
            t.cancel()
        try:
            writer.write(ws_build_frame(0x8, b"", mask=True))
            await writer.drain()
            writer.close()
        except Exception:
            pass


# ================================================================ load：并发压测
@dataclass
class LoadStats:
    connected: int = 0
    failed: int = 0
    frames: int = 0
    ping_sent: int = 0
    errors: list[str] = field(default_factory=list)
    connect_latencies: list[float] = field(default_factory=list)


async def load_one(idx: int, args, stats: LoadStats, stop: asyncio.Event) -> None:
    host, port = parse_ws_url(args.url)
    user_id = args.user_id + idx
    path = f"/{args.token}/{user_id}/1001/{args.room_id}"
    t0 = time.perf_counter()
    try:
        reader, writer = await ws_client_handshake(host, port, path)
    except Exception as exc:  # noqa: BLE001
        stats.failed += 1
        if len(stats.errors) < 5:
            stats.errors.append(f"conn {idx}: {exc!r}")
        return
    stats.connected += 1
    stats.connect_latencies.append((time.perf_counter() - t0) * 1000)

    async def read_loop() -> None:
        try:
            while True:
                opcode, _ = await ws_read_frame(reader)
                if opcode == 0x8:
                    return
                if opcode == 0x1:
                    stats.frames += 1
        except Exception:  # noqa: BLE001
            return

    async def heartbeat_loop() -> None:
        hb = build_immsg(CODE_HEARTBEAT, {"userId": user_id, "appId": APP_ID_LIVE, "token": args.token})
        while not stop.is_set():
            await ws_send_text(writer, hb, mask=True)
            stats.ping_sent += 1
            await asyncio.sleep(args.heartbeat)

    tasks = [asyncio.create_task(read_loop()), asyncio.create_task(heartbeat_loop())]
    await stop.wait()
    for t in tasks:
        t.cancel()
    try:
        writer.write(ws_build_frame(0x8, b"", mask=True))
        await writer.drain()
        writer.close()
    except Exception:
        pass


async def load_run(args) -> None:
    stop = asyncio.Event()
    stats = LoadStats()
    tasks = []
    interval = 1.0 / args.rate if args.rate > 0 else 0
    log("load", f"建立 {args.users} 个连接，速率 {args.rate}/s，持续 {args.duration}s ...")
    for i in range(args.users):
        tasks.append(asyncio.create_task(load_one(i, args, stats, stop)))
        if interval:
            await asyncio.sleep(interval)
    await asyncio.sleep(args.duration)
    stop.set()
    await asyncio.gather(*tasks, return_exceptions=True)

    total = stats.connected + stats.failed
    print("=" * 64)
    print(f"连接: 成功 {stats.connected} / 失败 {stats.failed} / 共 {total}")
    if stats.connect_latencies:
        lat = sorted(stats.connect_latencies)
        p50 = lat[len(lat) // 2]
        p99 = lat[min(len(lat) - 1, int(len(lat) * 0.99))]
        print(f"握手延迟: p50={p50:.2f}ms p99={p99:.2f}ms")
    print(f"收到帧: {stats.frames}  发送心跳: {stats.ping_sent}")
    if stats.errors:
        print("错误样例:")
        for e in stats.errors:
            print("  -", e)
    print("=" * 64)


# ================================================================ CLI
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="IM 长连接学习实验室（纯标准库）")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("serve", help="启动最小 IM 服务器（模拟 Java 端协议）")
    ps.add_argument("--host", default="127.0.0.1")
    ps.add_argument("--port", type=int, default=18086)
    ps.add_argument("--quiet", action="store_true")

    for name, helptext in (("client", "单连接客户端"), ("load", "并发压测")):
        pc = sub.add_parser(name, help=helptext)
        pc.add_argument("--url", default="ws://127.0.0.1:18086")
        pc.add_argument("--token", default="test-token%10001", help="IM token（格式 UUID%%appId）")
        pc.add_argument("--user-id", type=int, default=1001)
        pc.add_argument("--room-id", type=int, default=10001)
        pc.add_argument("--heartbeat", type=int, default=5, help="心跳间隔秒（生产 30s，实验默认 5s）")
        pc.add_argument("--duration", type=int, default=10)
        if name == "client":
            pc.add_argument("--send", default="", help="首次发送的弹幕内容")
            pc.add_argument("--send-interval", type=float, default=0, help="每隔 N 秒再发一条弹幕，0=只发一次")
            pc.add_argument("--no-ack", action="store_true", help="不自动回 ACK，用来观察服务端 5s 重发")
        else:
            pc.add_argument("--users", type=int, default=100)
            pc.add_argument("--rate", type=float, default=20, help="每秒建立连接数")
    return p


def main() -> None:
    args = build_parser().parse_args()
    try:
        if args.cmd == "serve":
            asyncio.run(MockImServer(args.host, args.port, verbose=not args.quiet).run())
        elif args.cmd == "client":
            stats = ClientStats()
            asyncio.run(client_run(args, stats))
            print("-" * 64)
            print(f"共收到 {stats.frames} 帧，按 code 分布: {stats.by_code}，解析错误 {stats.errors}")
        elif args.cmd == "load":
            asyncio.run(load_run(args))
    except KeyboardInterrupt:
        print("\n已退出")


if __name__ == "__main__":
    main()
