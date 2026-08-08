"""群控 / Pipe IPC 子系统。对应原版 src/bridge/(bridgeMain/bridgeApi/bridgeConfig/...)。

同机 main/sub 自动编排 + LAN 跨机发现通讯,/pipes 选择面板。
端口为 scaffold(is_enabled=False 默认):bridge 配置 + 消息接口骨架。
真实实现需 named pipe / LAN discovery;env CCP_ENABLE_BRIDGE=1 开启。
"""

from __future__ import annotations

import os


def is_bridge_enabled() -> bool:
    return os.environ.get("CCP_ENABLE_BRIDGE", "").lower() in ("1", "true", "yes", "on")


class BridgeConfig:
    """对应原版 bridgeConfig.ts。scaffold。"""

    def __init__(self) -> None:
        self.role: str = "main"  # main|sub
        self.parent_pipe: str | None = None
        self.lan_discovery: bool = False

    def is_enabled(self) -> bool:
        return is_bridge_enabled()


class BridgeSession:
    """对应原版 bridgeMain.ts:main/sub 会话编排。scaffold。"""

    def __init__(self, config: BridgeConfig):
        self.config = config
        self._sub_sessions: list[str] = []

    async def attach_sub(self, pipe_name: str) -> bool:
        """附加到 sub 实例。scaffold:返回 False。"""
        return False

    async def dispatch(self, msg: dict) -> dict | None:
        """转发消息到 sub。scaffold。"""
        return {"error": "bridge not implemented"}


__all__ = ["is_bridge_enabled", "BridgeConfig", "BridgeSession"]
