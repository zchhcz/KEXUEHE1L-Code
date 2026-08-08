"""MCP 工具名构建与解析。对应原版 packages/mcp-client/src/strings.ts。

MCP 工具名约定:`mcp__<server>__<tool>`(server/tool 名做归一化)。
路由:解析名 -> 按 server 名查 connections -> 该 server 的 call_tool。
"""

from __future__ import annotations

import re

MCP_PREFIX = "mcp__"


def normalize_name_for_mcp(name: str) -> str:
    """归一化 server/tool 名用于构建 mcp 工具名。对应原版 normalizeNameForMCP。

    非 [a-zA-Z0-9_-] 字符 -> _。claude.ai 前缀做额外清理。
    """
    if not name:
        return ""
    normalized = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
    # claude.ai " " 起首的特殊清理(连续下划线合并 + 首尾去 _)
    if name.startswith("claude.ai "):
        normalized = re.sub(r"_+", "_", normalized).strip("_")
    return normalized


def get_mcp_prefix(server_name: str) -> str:
    """`mcp__<server>__`。"""
    return f"{MCP_PREFIX}{normalize_name_for_mcp(server_name)}__"


def build_mcp_tool_name(server_name: str, tool_name: str) -> str:
    """`mcp__<server>__<tool>`。"""
    return f"{get_mcp_prefix(server_name)}{normalize_name_for_mcp(tool_name)}"


def mcp_info_from_string(name: str) -> dict | None:
    """反解 `mcp__server__tool` -> {serverName, toolName}。对应原版 mcpInfoFromString。"""
    if not name.startswith(MCP_PREFIX):
        return None
    rest = name[len(MCP_PREFIX):]
    parts = rest.split("__")
    if len(parts) < 2:
        return None
    # server 是第一段,tool 是其余(以防 tool 名本身含 __)
    server = parts[0]
    tool = "__".join(parts[1:])
    return {"serverName": server, "toolName": tool}
