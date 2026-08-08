"""Daemon 模式。对应原版 src/daemon/(main.ts / state.ts / workerRegistry.ts)。

后台常驻:TCP localhost 服务器,接收客户端查询请求,派发给 worker(asyncio task 跑
QueryEngine),流式回事件。客户端协议为 JSON 行(NDJSON)。

模块:
- state.py          DaemonState(活跃会话/worker 计数)
- worker_registry.py  worker 生命周期注册表
- server.py         DaemonServer(asyncio TCP localhost)+ 协议处理
- __init__.py       run_daemon 入口
"""

from ccp.daemon.server import DaemonServer, run_daemon
from ccp.daemon.state import DaemonState
from ccp.daemon.worker_registry import WorkerRegistry

__all__ = ["DaemonServer", "DaemonState", "WorkerRegistry", "run_daemon"]
