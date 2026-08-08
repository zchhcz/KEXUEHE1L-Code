"""MCP JSON-RPC 协议层。对应原版 @modelcontextprotocol/sdk 的帧封装/解析。

原版从不手写 JSON-RPC,而是调 SDK 的 client.request()/callTool() 等。
本模块自实现帧层:MCPClient 内部维护自增 id -> future 映射,
request() 发请求 await future;通知(无 id)无响应。

线协议:
- stdio:子进程 stdin/stdout 上的换行分隔 JSON(每帧一行)。
- http(Streamable HTTP):POST JSON 体到 url,响应为 application/json(单响应)
  或 text/event-stream(SSE 帧的响应/通知);Mcp-Session-Id 头需回传。
- sse:长连接读事件,POST 端点发请求。

方法常量(对应原版 SDK 调用点):
  initialize / notifications/initialized
  tools/list / tools/call
  resources/list / resources/read
  prompts/list / prompts/get
  roots/list(server->client) / notifications/cancelled / notifications/progress
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

# ── JSON-RPC 版本 ────────────────────────────────────────────────────────────
JSONRPC_VERSION = "2.0"

# ── 方法常量 ──────────────────────────────────────────────────────────────────
METHOD_INITIALIZE = "initialize"
METHOD_INITIALIZED = "notifications/initialized"
METHOD_TOOLS_LIST = "tools/list"
METHOD_TOOLS_CALL = "tools/call"
METHOD_RESOURCES_LIST = "resources/list"
METHOD_RESOURCES_READ = "resources/read"
METHOD_PROMPTS_LIST = "prompts/list"
METHOD_PROMPTS_GET = "prompts/get"
METHOD_ROOTS_LIST = "roots/list"
METHOD_CANCELLED = "notifications/cancelled"
METHOD_PROGRESS = "notifications/progress"
METHOD_LIST_CHANGED_TOOLS = "notifications/tools/list_changed"
METHOD_LIST_CHANGED_RESOURCES = "notifications/resources/list_changed"
# Channel 通知(server -> client,对应原版 notifications/claude/channel)
# 外部 IM(Discord/Slack/飞书/微信)经 MCP server 推消息入会话
METHOD_CHANNEL_NOTIFICATION = "notifications/claude/channel"
METHOD_CHANNEL_PERMISSION = "notifications/claude/channel/permission"
CHANNEL_TAG = "channel"

# MCP 协议版本(对应原版 SDK PROTOCOL_VERSION)
PROTOCOL_VERSION = "2025-06-18"

# 客户端能力(对应原版 {capabilities:{roots:{},elicitation:{}}})
CLIENT_CAPABILITIES = {"roots": {"listChanged": True}, "elicitation": {}}


@dataclass
class RpcRequest:
    """JSON-RPC 请求(有 id)。"""
    id: int | str
    method: str
    params: dict = field(default_factory=dict)

    def to_frame(self) -> dict:
        return {"jsonrpc": JSONRPC_VERSION, "id": self.id, "method": self.method, "params": self.params}


def make_notification(method: str, params: dict | None = None) -> dict:
    """JSON-RPC 通知(无 id,无响应)。"""
    msg: dict = {"jsonrpc": JSONRPC_VERSION, "method": method}
    if params:
        msg["params"] = params
    return msg


def parse_frame(line: str) -> dict | None:
    """解析一帧 JSON-RPC。对应原版 SDK 的消息解析。"""
    line = line.strip()
    if not line:
        return None
    try:
        return json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return None


@dataclass
class RpcError(Exception):
    """JSON-RPC error 响应。对应原版 McpError。"""
    code: int
    message: str
    data: Any = None

    def __str__(self) -> str:
        return f"McpError({self.code}): {self.message}"


# JSON-RPC 标准错误码
ERR_PARSE_ERROR = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603

# MCP 自定义错误码(对应原版)
ERR_CONNECTION_CLOSED = -32000
ERR_REQUEST_TIMEOUT = -32001
ERR_URL_ELICITATION_REQUIRED = -32042


def is_error_response(msg: dict) -> bool:
    return isinstance(msg, dict) and "error" in msg and "id" in msg


def is_response(msg: dict) -> bool:
    return isinstance(msg, dict) and "id" in msg and ("result" in msg or "error" in msg)


def is_notification(msg: dict) -> bool:
    return isinstance(msg, dict) and "method" in msg and "id" not in msg


def is_request(msg: dict) -> bool:
    return isinstance(msg, dict) and "method" in msg and "id" in msg


class RequestManager:
    """管理自增 id -> future 映射,匹配响应与请求。对应原版 SDK Client 内部的请求追踪。"""

    def __init__(self) -> None:
        self._next_id: int = 0
        self._pending: dict[int | str, asyncio.Future] = {}

    def next_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def register(self, req_id: int | str) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut
        return fut

    def resolve(self, msg: dict) -> bool:
        """匹配响应消息到 pending 请求。返回是否匹配成功。"""
        if not is_response(msg):
            return False
        rid = msg.get("id")
        fut = self._pending.pop(rid, None)
        if fut is None or fut.done():
            return False
        if "error" in msg and msg["error"]:
            err = msg["error"]
            fut.set_exception(RpcError(
                code=err.get("code", ERR_INTERNAL),
                message=err.get("message", "unknown error"),
                data=err.get("data"),
            ))
        else:
            fut.set_result(msg.get("result"))
        return True

    def fail_all(self, error: Exception) -> None:
        """连接断开:使所有 pending 请求失败。"""
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(error)
        self._pending.clear()
