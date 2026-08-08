"""MCP 客户端子系统。对应原版 packages/mcp-client + src/services/mcp。

自实现 JSON-RPC 帧层(protocol.py)+ 三种 transport(stdio/http/sse)+
MCPClient(client.py)+ MCPClientManager(manager.py)+ 配置加载(config.py)。
不依赖 @modelcontextprotocol/sdk。
"""

from __future__ import annotations

from ccp.services.mcp.client import MCPClient, McpAuthError, McpError, McpToolCallError, ServerInfo
from ccp.services.mcp.config import McpServerConfig, load_mcp_configs
from ccp.services.mcp.manager import MCPClientManager
from ccp.services.mcp.strings import build_mcp_tool_name, mcp_info_from_string, normalize_name_for_mcp

__all__ = [
    "MCPClient",
    "MCPClientManager",
    "McpServerConfig",
    "McpError",
    "McpToolCallError",
    "McpAuthError",
    "ServerInfo",
    "load_mcp_configs",
    "build_mcp_tool_name",
    "mcp_info_from_string",
    "normalize_name_for_mcp",
]
