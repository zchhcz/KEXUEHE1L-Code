"""ACP (Agent Client Protocol) 子系统。对应原版 src/services/acp/ + packages/acp-link/。

接入 Zed/Cursor 等 IDE:会话恢复 / Skills / 权限桥接。协议为 stdio JSON-RPC 2.0。
端口为 scaffold(is_enabled=False 默认):协议常量 + 消息类型 + 空客户端。
真实接入需配 ACP-compatible IDE;env CCP_ENABLE_ACP=1 开启。
"""

from __future__ import annotations

import os

ACP_PROTOCOL_VERSION = "1"

# 消息类型(对应原版 ACP 消息)
MESSAGE_TYPES = (
    "initialize",          # 客户端握手
    "authenticate",
    "session_new",         # 新会话
    "session_resume",      # 恢复会话
    "session_prompt",      # 发送 prompt
    "session_cancel",      # 取消
    "session_load",        # 加载历史
    "request_permission",  # 权限桥接
    "event",               # 服务端事件流
)


def is_acp_enabled() -> bool:
    return os.environ.get("CCP_ENABLE_ACP", "").lower() in ("1", "true", "yes", "on")


class ACPServer:
    """ACP 服务端 scaffold。对应原版 acp-link server。

    真实实现需 stdio JSON-RPC 帧层 + 会话映射 + 权限桥接回 QueryEngine。
    端口仅提供接口骨架,默认禁用。
    """

    def __init__(self) -> None:
        self._sessions: dict[str, dict] = {}

    def is_enabled(self) -> bool:
        return is_acp_enabled()

    async def handle_message(self, msg: dict) -> dict | None:
        """处理一条 ACP 消息。scaffold:返回 method not implemented。"""
        return {"error": {"code": -32601, "message": f"ACP not implemented: {msg.get('method', '?')}"}}


__all__ = ["ACP_PROTOCOL_VERSION", "MESSAGE_TYPES", "is_acp_enabled", "ACPServer"]
