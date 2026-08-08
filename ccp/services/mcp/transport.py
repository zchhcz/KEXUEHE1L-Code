"""MCP 传输层。对应原版 @modelcontextprotocol/sdk 的 transport 实现。

Transport 契约(对应原版 SDK Transport 接口):
  async start() / async send(message: dict) / async close()
  回调:on_message(dict) / on_close() / on_error(Exception)

四种 transport:
- StdioTransport:子进程 stdin/stdout 上的换行分隔 JSON。stderr 捕获(8MB 上限)。
- HttpTransport(Streamable HTTP):POST JSON 到 url,响应为 application/json 或
  text/event-stream(SSE 帧的响应/通知)。追踪 Mcp-Session-Id 头。
- SseTransport(legacy):建 SSE 长连接读事件 + POST 端点发请求。
- WsTransport:WebSocket 长连接双向收发 JSON-RPC 文本帧(MCP 规范 2025-03-26
  transports#sending-messages-to-the-server)。

原版用 SDK 的 StdioClientTransport / StreamableHTTPClientTransport / SSEClientTransport /
WebSocketTransport;此处用 asyncio + httpx + websockets 自实现。
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from typing import Any, Callable

# stderr 捕获上限(对应原版 captureStderr maxSize=8MB)
MAX_STDERR_BYTES = 8 * 1024 * 1024


class Transport:
    """Transport 基类。"""

    def __init__(self) -> None:
        self.on_message: Callable[[dict], Any] | None = None
        self.on_close: Callable[[], Any] | None = None
        self.on_error: Callable[[Exception], Any] | None = None
        self._closed = False

    async def start(self) -> None:
        raise NotImplementedError

    async def send(self, message: dict) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.on_close:
            try:
                self.on_close()
            except Exception:
                pass

    @property
    def closed(self) -> bool:
        return self._closed


# ============================================================================
# StdioTransport
# ============================================================================
class StdioTransport(Transport):
    """stdio transport。对应原版 StdioClientTransport。

    spawn(command, args, env);stdin 写换行分隔 JSON,stdout 逐行读解析。
    """

    def __init__(self, command: str, args: list[str] | None = None, env: dict | None = None,
                 cwd: str | None = None) -> None:
        super().__init__()
        self.command = command
        self.args = args or []
        # 合并环境(继承当前进程 + server env)
        self.env = {**os.environ, **(env or {})}
        self.cwd = cwd
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_buf: bytearray = bytearray()
        self._read_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()

    async def start(self) -> None:
        # Windows 用 shell,posix 直接 exec
        if sys.platform == "win32":
            import shlex
            cmd_str = " ".join([self.command, *self.args])
            self._proc = await asyncio.create_subprocess_shell(
                cmd_str,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self.env,
                cwd=self.cwd,
            )
        else:
            self._proc = await asyncio.create_subprocess_exec(
                self.command, *self.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self.env,
                cwd=self.cwd,
            )
        # 启动读循环
        self._read_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._read_stderr_loop())

    async def _read_loop(self) -> None:
        if self._proc is None or self._proc.stdout is None:
            return
        try:
            while True:
                line = await self._proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if self.on_message:
                    self.on_message(msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                self.on_error(e)
        finally:
            # stdout EOF -> 连接关闭
            if not self._closed:
                await self.close()

    async def _read_stderr_loop(self) -> None:
        if self._proc is None or self._proc.stderr is None:
            return
        try:
            while True:
                chunk = await self._proc.stderr.read(4096)
                if not chunk:
                    break
                if len(self._stderr_buf) < MAX_STDERR_BYTES:
                    self._stderr_buf.extend(chunk[:MAX_STDERR_BYTES - len(self._stderr_buf)])
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    @property
    def stderr_output(self) -> str:
        return self._stderr_buf.decode("utf-8", errors="replace")

    async def send(self, message: dict) -> None:
        if self._closed or self._proc is None or self._proc.stdin is None:
            raise ConnectionError("stdio transport is closed")
        async with self._send_lock:
            data = (json.dumps(message) + "\n").encode("utf-8")
            self._proc.stdin.write(data)
            await self._proc.stdin.drain()

    async def close(self) -> None:
        if self._closed:
            return
        await super().close()
        proc = self._proc
        # 取消读任务
        for task in (self._read_task, self._stderr_task):
            if task and not task.done():
                task.cancel()
        if proc is not None:
            # 关 stdin
            try:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
            except Exception:
                pass
            # 信号升级:SIGINT(100ms)->SIGTERM(400ms)->SIGKILL(600ms),对应原版 terminateWithSignalEscalation
            await _terminate_with_escalation(proc)


async def _terminate_with_escalation(proc: asyncio.subprocess.Process) -> None:
    """子进程终止。对应原版 terminateWithSignalEscalation(SIGINT->SIGTERM->SIGKILL)。

    Windows 不支持 POSIX 信号,退化为 terminate()->kill()。
    """
    if proc.returncode is not None:
        return

    async def _try_signal(sig, delay_ms: float) -> bool:
        if proc.returncode is not None:
            return True
        try:
            proc.send_signal(sig)
        except (ProcessLookupError, OSError, ValueError):
            # Windows: send_signal 对多数信号抛 ValueError -> 退化为 terminate
            try:
                proc.terminate()
            except (ProcessLookupError, OSError):
                pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=delay_ms / 1000)
            return True
        except asyncio.TimeoutError:
            return proc.returncode is not None

    is_win = sys.platform == "win32"
    if not is_win:
        if await _try_signal(signal.SIGINT, 100):
            return
        if await _try_signal(signal.SIGTERM, 400):
            return
    else:
        # Windows:terminate()(TerminateProcess)直接杀
        if await _try_signal(None, 400):
            return
    # 最终 SIGKILL / kill
    try:
        proc.kill()
        await asyncio.wait_for(proc.wait(), timeout=0.6)
    except (ProcessLookupError, asyncio.TimeoutError, OSError):
        pass


# ============================================================================
# HttpTransport(Streamable HTTP)
# ============================================================================
class HttpTransport(Transport):
    """Streamable HTTP transport。对应原版 StreamableHTTPClientTransport。

    每次 send() POST JSON 到 url;响应为 application/json(单响应)或
    text/event-stream(SSE 帧的响应/通知)。追踪 Mcp-Session-Id 头回传。
    """

    def __init__(self, url: str, headers: dict | None = None, timeout: float = 600.0) -> None:
        super().__init__()
        self.url = url
        self.headers = headers or {}
        self.timeout = timeout
        self._client = None  # httpx.AsyncClient
        self._session_id: str | None = None

    async def start(self) -> None:
        import httpx
        self._client = httpx.AsyncClient(timeout=self.timeout)

    async def send(self, message: dict) -> None:
        if self._closed or self._client is None:
            raise ConnectionError("http transport is closed")
        req_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
        }
        if self._session_id:
            req_headers["Mcp-Session-Id"] = self._session_id
        # Q4 修复:用 client.stream() + aiter_lines() 流式读响应,而非 client.post()
        # 一次性缓冲整个响应体(.text/.json 会阻塞到连接关闭)。MCP server 用 Streamable
        # HTTP 持续推送 SSE 事件(响应 + 进度通知分帧)时,one-shot 读会挂起直到 server
        # 关流,工具调用超时无响应。流式读让 on_message 增量触发(进度通知即时到达)。
        # aiter_lines() 内部缓冲跨 chunk 粘包,无需手写增量 SSE 状态机(同文件 _sse_loop
        # 已用同一模式)。Mcp-Session-Id 是响应头,stream 打开即拿。
        try:
            async with self._client.stream("POST", self.url, json=message, headers=req_headers) as resp:
                # 追踪 session id(响应头,stream 打开即可读)
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self._session_id = sid
                if resp.status_code >= 400:
                    body = await resp.aread()
                    err = ConnectionError(f"HTTP {resp.status_code}: {body.decode('utf-8', 'replace')[:500]}")
                    if self.on_error:
                        self.on_error(err)
                    raise err
                content_type = resp.headers.get("content-type", "")
                if "text/event-stream" in content_type:
                    # SSE 帧可能含多个 data: 行(响应 + 通知);逐行增量解析
                    data_lines: list[str] = []
                    async for line in resp.aiter_lines():
                        if line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
                        elif line == "" and data_lines:
                            try:
                                frame = json.loads("\n".join(data_lines))
                                if self.on_message:
                                    self.on_message(frame)
                            except (json.JSONDecodeError, ValueError):
                                pass
                            data_lines = []
                    # 尾帧(无最终空行)
                    if data_lines:
                        try:
                            frame = json.loads("\n".join(data_lines))
                            if self.on_message:
                                self.on_message(frame)
                        except (json.JSONDecodeError, ValueError):
                            pass
                else:
                    # 单 JSON 响应
                    body = await resp.aread()
                    try:
                        msg = json.loads(body.decode("utf-8"))
                        if self.on_message:
                            self.on_message(msg)
                    except (json.JSONDecodeError, ValueError):
                        pass
        except ConnectionError:
            # HTTP 4xx 已经通过 on_error 上报,直接冒泡
            raise
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                self.on_error(e)
            raise

    async def close(self) -> None:
        if self._closed:
            return
        await super().close()
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None


def _parse_sse_frames(text: str) -> list[dict]:
    """解析 SSE 流为 JSON 消息帧列表。每条 event 的 data 拼接后 json.loads。"""
    frames: list[dict] = []
    data_lines: list[str] = []
    for line in text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line == "" and data_lines:
            # 事件边界
            try:
                frames.append(json.loads("\n".join(data_lines)))
            except (json.JSONDecodeError, ValueError):
                pass
            data_lines = []
    if data_lines:
        try:
            frames.append(json.loads("\n".join(data_lines)))
        except (json.JSONDecodeError, ValueError):
            pass
    return frames


# ============================================================================
# SseTransport(legacy)
# ============================================================================
class SseTransport(Transport):
    """SSE transport(legacy)。对应原版 SSEClientTransport。

    建 SSE 长连接读事件(端点事件),POST 到消息端点发请求。
    简化:用 httpx 流式读 SSE,POST 端点由首条 endpoint 事件动态获取。
    """

    def __init__(self, url: str, headers: dict | None = None, timeout: float = 600.0) -> None:
        super().__init__()
        self.url = url
        self.headers = headers or {}
        self.timeout = timeout
        self._client = None
        self._post_endpoint: str | None = None
        self._read_task: asyncio.Task | None = None

    async def start(self) -> None:
        import httpx
        self._client = httpx.AsyncClient(timeout=self.timeout)
        # 启动 SSE 长连接读循环
        self._read_task = asyncio.create_task(self._sse_loop())

    async def _sse_loop(self) -> None:
        import httpx
        try:
            async with self._client.stream("GET", self.url, headers=self.headers) as resp:
                if resp.status_code >= 400:
                    if self.on_error:
                        self.on_error(ConnectionError(f"SSE {resp.status_code}"))
                    return
                event_data: list[str] = []
                event_name: str | None = None
                async for line in resp.aiter_lines():
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:"):
                        event_data.append(line[5:].lstrip())
                    elif line == "" and event_data:
                        payload = "\n".join(event_data)
                        if event_name == "endpoint" and not payload.startswith("{"):
                            # 消息端点(相对/绝对 URL)
                            self._post_endpoint = _resolve_url(self.url, payload)
                        else:
                            try:
                                msg = json.loads(payload)
                                if self.on_message:
                                    self.on_message(msg)
                            except (json.JSONDecodeError, ValueError):
                                pass
                        event_data = []
                        event_name = None
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            if not self._closed and self.on_error:
                self.on_error(e)
        finally:
            if not self._closed:
                await self.close()

    async def send(self, message: dict) -> None:
        if self._closed or self._client is None:
            raise ConnectionError("sse transport is closed")
        endpoint = self._post_endpoint or self.url
        req_headers = {"Content-Type": "application/json", **self.headers}
        resp = await self._client.post(endpoint, json=message, headers=req_headers)
        if resp.status_code < 400:
            # 响应可能直接是 JSON(非 SSE 模式)
            content_type = resp.headers.get("content-type", "")
            if "text/event-stream" not in content_type:
                try:
                    msg = resp.json()
                    if self.on_message:
                        self.on_message(msg)
                except (json.JSONDecodeError, ValueError):
                    pass
        else:
            raise ConnectionError(f"SSE POST {resp.status_code}: {resp.text[:500]}")

    async def close(self) -> None:
        if self._closed:
            return
        await super().close()
        if self._read_task and not self._read_task.done():
            self._read_task.cancel()
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None


def _resolve_url(base: str, url: str) -> str:
    """相对 URL 解析为绝对(基于 base)。"""
    if url.startswith("http://") or url.startswith("https://"):
        return url
    from urllib.parse import urljoin
    return urljoin(base, url)


# ============================================================================
# WsTransport(WebSocket)
# ============================================================================
# MCP 规范(2025-03-26)WebSocket transport:建一条 ws 长连接,客户端/服务端双向
# 收发 JSON-RPC 文本帧(非 SSE 分帧)。对应原版 SDK 的 WebSocketTransport(由
# client.ts:736 `new WebSocketTransport(wsClient)` 包装一个 ws.WebSocket)。
# 此处用 `websockets` 库(asyncio client)自实现,与 SseTransport 同构:长连接读循环
# + send() 发文本帧。原版额外支持 mtls/proxy;端口简化为核心(headers + mcp
# subprotocol),proxy/mtls 留扩展点(env 未配即不启用)。
WS_SUBPROTOCOL = "mcp"  # MCP 规范要求的 WebSocket subprotocol


class WsTransport(Transport):
    """WebSocket transport。对应原版 WebSocketTransport。

    建一条 ws 长连接:start() 连接 + 起读循环 task 逐帧 recv -> on_message;
    send() 把 JSON 写为文本帧。连接关闭(服务端关/出错)-> on_close。
    """

    def __init__(self, url: str, headers: dict | None = None, timeout: float = 600.0) -> None:
        super().__init__()
        self.url = url
        self.headers = headers or {}
        self.timeout = timeout
        self._conn = None  # websockets ClientConnection
        self._read_task: asyncio.Task | None = None

    async def start(self) -> None:
        # 惰性导入:无 websockets 库的环境(ws server 罕见)不致 import 失败。
        import websockets

        # MCP 规范要求客户端协商 "mcp" subprotocol;服务端据此识别 MCP 流。
        subprotocols = [WS_SUBPROTOCOL]
        try:
            # connect() 是 async context manager;await __aenter__ 拿到已建连接。
            # additional_headers 透传鉴权头(Authorization/Bearer 等)。
            self._conn = await websockets.connect(
                self.url,
                additional_headers=self.headers or None,
                subprotocols=subprotocols,
                open_timeout=self.timeout,
                ping_interval=20,  # 保活(对应原版 ws 默认心跳)
                ping_timeout=20,
                close_timeout=5,
            )
        except Exception as e:
            if self.on_error:
                self.on_error(e)
            raise
        self._read_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        if self._conn is None:
            return
        try:
            while True:
                # recv() 返回 str(文本帧,decode=True 默认)。MCP 消息恒为 JSON 文本。
                raw = await self._conn.recv(decode=True)
                if isinstance(raw, (bytes, bytearray)):
                    raw = raw.decode("utf-8", errors="replace")
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, ValueError):
                    continue
                if self.on_message:
                    self.on_message(msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            # ConnectionClosed 属正常关闭路径(服务端主动关);仅未关时上报错误
            if not self._closed and self.on_error:
                self.on_error(e)
        finally:
            if not self._closed:
                await self.close()

    async def send(self, message: dict) -> None:
        if self._closed or self._conn is None:
            raise ConnectionError("websocket transport is closed")
        # 发文本帧(text=True)。JSON 序列化 ensure_ascii=False 保留 CJK。
        data = json.dumps(message, ensure_ascii=False)
        try:
            await self._conn.send(data)
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                self.on_error(e)
            raise

    async def close(self) -> None:
        if self._closed:
            return
        await super().close()
        if self._read_task and not self._read_task.done():
            self._read_task.cancel()
            try:
                await self._read_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self._conn is not None:
            try:
                await self._conn.close()
            except Exception:
                pass
            self._conn = None
