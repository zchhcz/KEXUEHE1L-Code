"""Remote Control 子系统。对应原版 src/remote/ + packages/remote-control-server/。

Docker 部署远程界面,手机可用。包含:RemoteSessionManager(会话管理)、
SessionsWebSocket(实时通讯)、SDK 消息适配、远程权限桥接。
端口为 scaffold(is_enabled=False 默认);真实部署需起 remote-control-server(Docker)。
env CCP_ENABLE_REMOTE=1 开启。
"""

from __future__ import annotations

import os


def is_remote_enabled() -> bool:
    return os.environ.get("CCP_ENABLE_REMOTE", "").lower() in ("1", "true", "yes", "on")


class RemoteSessionManager:
    """对应原版 src/remote/RemoteSessionManager.ts。scaffold。"""

    def __init__(self) -> None:
        self._sessions: dict[str, dict] = {}

    def is_enabled(self) -> bool:
        return is_remote_enabled()

    async def create_session(self) -> str:
        """创建远程会话。scaffold。"""
        raise NotImplementedError("Remote control server not deployed (see packages/remote-control-server/)")


__all__ = ["is_remote_enabled", "RemoteSessionManager"]
