"""MCPClientManager:多 server 管理。对应原版 packages/mcp-client/src/manager.ts(McpManager)
+ discovery.ts(discoverTools)。

职责:
- connect(name, config) / disconnect / disconnect_all
- get_tools(server) / get_all_tools():把 server 工具转为 Tool 实例(复用 make_mcp_tool)
- call_tool(server, tool, args):路由到对应 MCPClient.call_tool
- 工具缓存(LRU 20)、断连失效
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Any

from ccp.services.mcp.client import MCPClient, McpError
from ccp.services.mcp.strings import build_mcp_tool_name

# LRU 缓存大小(对应原版 MCP_FETCH_CACHE_SIZE)
TOOLS_CACHE_SIZE = 20


class MCPClientManager:
    """多 MCP server 管理器。对应原版 McpManager。"""

    def __init__(self) -> None:
        self._connections: dict[str, MCPClient] = {}
        self._tools_cache: OrderedDict[str, list] = OrderedDict()
        self._connect_lock = asyncio.Lock()

    @property
    def name(self) -> str:
        return "mcp-manager"

    # ── 连接 ──────────────────────────────────────────────────────────────
    async def connect(self, name: str, config: dict, **kwargs) -> MCPClient:
        async with self._connect_lock:
            if name in self._connections and self._connections[name].connected:
                return self._connections[name]
            client = MCPClient(name=name)
            await client.connect(config, **kwargs)
            self._connections[name] = client
            # 预取工具
            try:
                tools = await client.list_tools()
                self._cache_tools(name, tools)
            except Exception:
                pass
            return client

    async def disconnect(self, name: str) -> None:
        async with self._connect_lock:
            client = self._connections.pop(name, None)
            self._tools_cache.pop(name, None)
            if client is not None:
                await client.disconnect()

    async def disconnect_all(self) -> None:
        async with self._connect_lock:
            for client in list(self._connections.values()):
                try:
                    await client.disconnect()
                except Exception:
                    pass
            self._connections.clear()
            self._tools_cache.clear()

    def connected_clients(self) -> list[MCPClient]:
        return [c for c in self._connections.values() if c.connected]

    def get_connection(self, name: str) -> MCPClient | None:
        return self._connections.get(name)

    # ── 工具 ──────────────────────────────────────────────────────────────
    async def get_tools(self, server_name: str) -> list:
        """取某 server 的工具(转 Tool 实例)。优先缓存,否则 list_tools 后缓存。"""
        if server_name in self._tools_cache:
            # LRU touch
            self._tools_cache.move_to_end(server_name)
            return self._tools_cache[server_name]
        client = self._connections.get(server_name)
        if client is None or not client.connected:
            return []
        try:
            raw_tools = await client.list_tools()
        except Exception:
            return []
        self._cache_tools(server_name, raw_tools)
        return self._tools_cache[server_name]

    def get_all_tools(self) -> list:
        """拍平所有 server 的已构建工具。"""
        all_tools: list = []
        for name in list(self._tools_cache):
            all_tools.extend(self._tools_cache[name])
        return all_tools

    async def call_tool(self, server_name: str, tool_name: str, args: dict, **kwargs) -> dict:
        """路由调用。对应原版 manager.callTool -> callMcpTool。"""
        client = self._connections.get(server_name)
        if client is None or not client.connected:
            raise McpError(f"MCP server '{server_name}' not connected")
        return await client.call_tool(tool_name, args, **kwargs)

    def _cache_tools(self, server_name: str, raw_tools: list) -> None:
        # 真正构建并缓存 Tool 实例(原实现忽略 raw_tools 存空 list,
        # 导致 connect() 预取把缓存污染为空,get_all_tools() 永远返回 [],
        # MCP 工具永不进入 API schema——见 Problem.md S10)。
        tools: list = []
        for t in raw_tools:
            try:
                tools.append(self._build_tool(server_name, t))
            except Exception:
                pass
        self._tools_cache[server_name] = tools
        while len(self._tools_cache) > TOOLS_CACHE_SIZE:
            self._tools_cache.popitem(last=False)

    def _build_tool(self, server_name: str, raw: dict):
        """把 server 工具描述转为 Tool 实例。对应原版 discovery.ts discoverTools。

        复用现有 make_mcp_tool 工厂(name/mcp_info/input_json_schema/_mcp_description),
        再叠加 annotations(_meta)派生的 read-only/concurrency/destructive/search_hint。
        """
        from ccp.tools.mcp_lsp import make_mcp_tool

        tool_name = raw.get("name", "")
        description = raw.get("description", "") or ""
        input_schema = raw.get("inputSchema") or {"type": "object", "properties": {}}
        tool = make_mcp_tool(server_name, tool_name, description, input_schema)
        # annotations 派生(对应原版 tool.annotations?.readOnlyHint 等)
        annotations = raw.get("annotations") or {}
        meta = raw.get("_meta") or {}
        read_only = bool(annotations.get("readOnlyHint", False))
        destructive = bool(annotations.get("destructiveHint", False))
        open_world = bool(annotations.get("openWorldHint", False))
        # 实例属性覆盖方法(instance attr shadows class method;调用时不传 self)
        tool.is_read_only = lambda input_, _r=read_only: _r  # type: ignore[assignment]
        tool.is_concurrency_safe = lambda input_, _r=read_only: _r  # type: ignore[assignment]
        tool.is_destructive = lambda input_, _d=destructive: _d  # type: ignore[assignment]
        tool.is_open_world = lambda input_, _o=open_world: _o  # type: ignore[assignment]
        # _meta 派生
        if meta.get("anthropic/searchHint"):
            tool.search_hint = meta["anthropic/searchHint"]
        if meta.get("anthropic/alwaysLoad"):
            tool.always_load = True
        return tool
