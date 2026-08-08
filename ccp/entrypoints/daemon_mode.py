"""Daemon 模式入口。对应原版 src/daemon/main.ts 的 CLI 启动路径。

--daemon flag:起常驻 TCP 服务器(NDJSON 协议),每条 query 派一个独立 QueryEngine
worker 处理,流式回事件。客户端协议见 ccp.daemon.server。
"""

from __future__ import annotations

import asyncio
import dataclasses
import sys
from typing import Callable

from ccp.daemon.server import DaemonServer
from ccp.engine import EngineOptions, QueryEngine


def run_daemon_cli(
    options: EngineOptions,
    *,
    host: str | None = None,
    port: int | None = None,
) -> int:
    """启动 daemon 模式:常驻 TCP 服务器,持续运行直到 Ctrl+C。

    host/port 为 None 时回退 env(CCP_DAEMON_HOST/CCP_DAEMON_PORT)再回退默认
    (127.0.0.1 / 0=自动选端口)。"""
    engine_factory = _make_engine_factory(options)
    try:
        asyncio.run(_serve(engine_factory, host, port))
    except KeyboardInterrupt:
        print("\n[daemon] shutting down", file=sys.stderr)
    return 0


def _make_engine_factory(options: EngineOptions) -> Callable[[str, str | None], QueryEngine]:
    """构造 engine_factory(prompt, model):每条 query 一个独立会话的 QueryEngine。"""

    def factory(prompt: str, model: str | None) -> QueryEngine:
        # 每条 query 独立会话(session_id=None -> 自动生成),非交互一次性
        opts = dataclasses.replace(
            options,
            session_id=None,
            model=model or options.model,
            is_non_interactive=True,
        )
        return QueryEngine(opts)

    return factory


async def _serve(
    engine_factory,
    host: str | None,
    port: int | None,
    *,
    ready: Callable[[str, int], None] | None = None,
) -> None:
    """启动 DaemonServer 并持续运行直到被取消/中断。

    ready(h, p) 在 server 开始监听后回调(测试用;生产为 None)。"""
    server = DaemonServer(host=host, port=port)
    server.set_engine_factory(engine_factory)
    h, p = await server.start()
    print(f"[daemon] listening on {h}:{p}", file=sys.stderr, flush=True)
    if ready is not None:
        ready(h, p)
    try:
        await asyncio.Event().wait()  # 持续运行直到 cancel(Ctrl+C)
    finally:
        await server.stop()
