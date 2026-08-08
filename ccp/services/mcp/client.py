"""MCPClient:单个 MCP server 的客户端。对应原版 SDK Client + packages/mcp-client connection/discovery/execution。

职责:
- connect(config):建 transport -> initialize 握手 -> 记 capabilities/serverVersion/instructions -> 发 notifications/initialized
- list_tools / call_tool / list_resources / read_resource / list_prompts / get_prompt
- disconnect

不依赖 @modelcontextprotocol/sdk,自实现 JSON-RPC over Transport(见 protocol.py + transport.py)。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from ccp.services.mcp.protocol import (
    CLIENT_CAPABILITIES,
    METHOD_INITIALIZED,
    METHOD_INITIALIZE,
    METHOD_PROMPTS_GET,
    METHOD_PROMPTS_LIST,
    METHOD_RESOURCES_LIST,
    METHOD_RESOURCES_READ,
    METHOD_ROOTS_LIST,
    METHOD_TOOLS_CALL,
    METHOD_TOOLS_LIST,
    PROTOCOL_VERSION,
    RequestManager,
    RpcError,
    make_notification,
)
from ccp.services.mcp.transport import (
    HttpTransport,
    SseTransport,
    StdioTransport,
    Transport,
    WsTransport,
)

# 连接超时(对应原版 DEFAULT_CONNECTION_TIMEOUT_MS)
DEFAULT_CONNECTION_TIMEOUT_MS = 30_000
# 工具调用默认超时(对应原版 DEFAULT_MCP_TOOL_TIMEOUT_MS,~无限)
DEFAULT_TOOL_TIMEOUT_MS = 100_000_000
# server 指令截断上限(对应原版 MAX_MCP_DESCRIPTION_LENGTH)
MAX_INSTRUCTIONS_LENGTH = 2048


@dataclass
class McpError(Exception):
    """MCP 通用错误。"""
    message: str
    code: int | None = None

    def __str__(self) -> str:
        return self.message


@dataclass
class McpToolCallError(McpError):
    """工具调用返回 isError=True(对应原版 McpToolCallError)。"""


@dataclass
class McpAuthError(McpError):
    """工具调用 401 未授权(对应原版 McpAuthError)。"""


@dataclass
class ServerInfo:
    name: str
    version: str = ""
    instructions: str | None = None
    capabilities: dict = field(default_factory=dict)


class MCPClient:
    """单个 MCP server 客户端。对应原版 SDK Client + ConnectedMCPServer。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.server_info: ServerInfo | None = None
        self.connected: bool = False
        self._transport: Transport | None = None
        self._requests = RequestManager()
        self._connect_lock = asyncio.Lock()

    # ── 连接 ──────────────────────────────────────────────────────────────
    async def connect(self, config: dict, *, timeout_ms: int = DEFAULT_CONNECTION_TIMEOUT_MS) -> None:
        async with self._connect_lock:
            if self.connected:
                return
            transport = _build_transport(config)
            transport.on_message = self._on_message
            transport.on_close = self._on_close
            transport.on_error = self._on_error
            self._transport = transport
            await transport.start()
            try:
                await asyncio.wait_for(self._do_initialize(timeout_ms), timeout=timeout_ms / 1000)
            except (asyncio.TimeoutError, Exception):
                await transport.close()
                raise
            self.connected = True

    async def _do_initialize(self, timeout_ms: int) -> None:
        client_info = {
            "name": "kexuehe1l-code-python",
            "title": "KEXUEHE1LCode (Python)",
            "version": "2.8.3",
        }
        params = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": CLIENT_CAPABILITIES,
            "clientInfo": client_info,
        }
        result = await self._request(METHOD_INITIALIZE, params)
        # 记 server 信息
        server_info = (result or {}).get("serverInfo", {})
        caps = (result or {}).get("capabilities", {})
        instructions = (result or {}).get("instructions")
        if instructions and len(instructions) > MAX_INSTRUCTIONS_LENGTH:
            instructions = instructions[:MAX_INSTRUCTIONS_LENGTH]
        self.server_info = ServerInfo(
            name=server_info.get("name", self.name),
            version=server_info.get("version", ""),
            instructions=instructions,
            capabilities=caps or {},
        )
        # 发 notifications/initialized
        await self._notify(METHOD_INITIALIZED)

    def _on_message(self, msg: dict) -> None:
        # 响应 -> 匹配 pending 请求;通知/请求 -> 暂不处理(host 可扩展 roots/list 回应)
        if "id" in msg and ("result" in msg or "error" in msg):
            self._requests.resolve(msg)
        # server->client 请求(如 roots/list)回空成功(对应原版 ListRoots handler)
        elif "method" in msg and "id" in msg:
            method = msg.get("method")
            if method == METHOD_ROOTS_LIST:
                self._respond(msg["id"], {"roots": [{"uri": "file://" + _cwd()}]})
            else:
                self._respond(msg["id"], {})
        # server->client 通知(无 id):channels/cancelled/progress/list_changed
        elif "method" in msg and "id" not in msg:
            self._handle_notification(msg)

    def _handle_notification(self, msg: dict) -> None:
        """处理 server->client 通知。对应原版 channel notification handler。
        channels:notifications/claude/channel -> ChannelDispatcher.enqueue_channel_message。
        其他通知(cancelled/progress/tools/list_changed)静默忽略(端口简化)。"""
        from ccp.services.mcp.protocol import (
            METHOD_CHANNEL_NOTIFICATION,
            is_notification,
        )

        if not is_notification(msg):
            return
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == METHOD_CHANNEL_NOTIFICATION:
            # channels 开启时才入队(对齐原版 gateChannelServer 注册守卫)
            try:
                from ccp.services.channels import is_channels_enabled

                if not is_channels_enabled():
                    return
                from ccp.services.channels import get_channel_dispatcher

                get_channel_dispatcher().enqueue_channel_message(
                    server_name=self.name,
                    content=params.get("content", ""),
                    meta=params.get("meta"),
                )
            except Exception:
                pass
        # cancelled/progress/list_changed:端口暂不处理(无对应 UI/任务订阅)

    def _on_close(self) -> None:
        self.connected = False
        self._requests.fail_all(McpError("connection closed"))

    def _on_error(self, err: Exception) -> None:
        self.connected = False
        self._requests.fail_all(err)

    async def disconnect(self) -> None:
        if self._transport is not None:
            await self._transport.close()
        self.connected = False
        self._requests.fail_all(McpError("disconnected"))

    # ── JSON-RPC 收发 ─────────────────────────────────────────────────────
    async def _request(self, method: str, params: dict | None = None, *,
                       timeout: float | None = None) -> Any:
        if self._transport is None:
            raise McpError("not connected")
        req_id = self._requests.next_id()
        fut = self._requests.register(req_id)
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        try:
            await self._transport.send(msg)
        except Exception as e:
            self._requests._pending.pop(req_id, None)
            raise McpError(f"failed to send {method}: {e}") from e
        try:
            if timeout is not None:
                return await asyncio.wait_for(fut, timeout=timeout)
            return await fut
        except asyncio.TimeoutError as e:
            raise McpError(f"request {method} timed out after {timeout}s") from e

    async def _notify(self, method: str, params: dict | None = None) -> None:
        if self._transport is None:
            return
        msg = make_notification(method, params)
        await self._transport.send(msg)

    def _respond(self, req_id, result: dict) -> None:
        """回应 server->client 请求。"""
        if self._transport is None:
            return
        msg = {"jsonrpc": "2.0", "id": req_id, "result": result}
        asyncio.create_task(self._transport.send(msg))

    # ── 工具/资源/prompts 操作 ────────────────────────────────────────────
    async def list_tools(self) -> list[dict]:
        result = await self._request(METHOD_TOOLS_LIST, {})
        return (result or {}).get("tools", [])

    async def call_tool(self, tool_name: str, args: dict, *,
                        on_progress=None, timeout: float | None = None) -> dict:
        effective_timeout = timeout or (DEFAULT_TOOL_TIMEOUT_MS / 1000)
        params: dict = {"name": tool_name, "arguments": args or {}}
        result = await self._request(METHOD_TOOLS_CALL, params, timeout=effective_timeout)
        result = result or {}
        if result.get("isError"):
            content = result.get("content", [])
            text = ""
            if isinstance(content, list) and content:
                text = content[0].get("text", "") if isinstance(content[0], dict) else str(content[0])
            raise McpToolCallError(message=text or "tool call returned error")
        return result

    async def list_resources(self) -> list[dict]:
        if not self._has_capability("resources"):
            return []
        result = await self._request(METHOD_RESOURCES_LIST, {})
        return (result or {}).get("resources", [])

    async def read_resource(self, uri: str) -> dict:
        result = await self._request(METHOD_RESOURCES_READ, {"uri": uri})
        return result or {}

    async def list_prompts(self) -> list[dict]:
        if not self._has_capability("prompts"):
            return []
        result = await self._request(METHOD_PROMPTS_LIST, {})
        return (result or {}).get("prompts", [])

    async def get_prompt(self, name: str, arguments: dict | None = None) -> dict:
        params: dict = {"name": name}
        if arguments:
            params["arguments"] = arguments
        result = await self._request(METHOD_PROMPTS_GET, params)
        return result or {}

    @property
    def instructions(self) -> str | None:
        return self.server_info.instructions if self.server_info else None

    def _has_capability(self, key: str) -> bool:
        return bool(self.server_info and self.server_info.capabilities.get(key))


# ============================================================================
# transport 工厂
# ============================================================================
def _build_transport(config: dict) -> Transport:
    """按 config.type 建 transport。无 type 默认 stdio(对应原版 back-compat)。"""
    stype = (config.get("type") or "stdio").lower()
    if stype == "stdio":
        command = config.get("command")
        if not command:
            raise McpError("stdio server config requires 'command'")
        return StdioTransport(
            command=command,
            args=config.get("args", []),
            env=config.get("env"),
            cwd=config.get("cwd"),
        )
    if stype == "http":
        url = config.get("url")
        if not url:
            raise McpError("http server config requires 'url'")
        return HttpTransport(url=url, headers=config.get("headers", {}))
    if stype == "sse":
        url = config.get("url")
        if not url:
            raise McpError("sse server config requires 'url'")
        return SseTransport(url=url, headers=config.get("headers", {}))
    if stype == "ws":
        url = config.get("url")
        if not url:
            raise McpError("ws server config requires 'url'")
        return WsTransport(url=url, headers=config.get("headers", {}))
    raise McpError(f"unsupported transport type: {stype}")


def _cwd() -> str:
    import os
    return os.getcwd()
