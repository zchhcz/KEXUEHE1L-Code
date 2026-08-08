"""Daemon TCP 服务器 + 协议。对应原版 src/daemon/main.ts。

NDJSON 协议:
- 客户端 -> 服务端:{"type":"query","prompt":"...","model":"...?"}
- 服务端 -> 客户端:逐行 {"type":"event",...}(流式) -> {"type":"done"}
- {"type":"status"} -> 服务端返回 {"type":"status",...state}

env:CCP_DAEMON_PORT(默认 0=自动选可用端口;CCP_DAEMON_HOST 默认 127.0.0.1)。
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from ccp.daemon.state import DaemonState
from ccp.daemon.worker_registry import WorkerRegistry


class DaemonServer:
    """对应原版 daemon main(asyncio TCP localhost server)。"""

    def __init__(self, *, host: str | None = None, port: int | None = None):
        self.host = host or os.environ.get("CCP_DAEMON_HOST", "127.0.0.1")
        self.port = port if port is not None else int(os.environ.get("CCP_DAEMON_PORT", "0"))
        self.state = DaemonState()
        self.registry = WorkerRegistry(self.state)
        self._server: asyncio.AbstractServer | None = None
        self._engine_factory = None

    def set_engine_factory(self, factory) -> None:
        """设置 engine 工厂:factory(prompt, model) -> QueryEngine。"""
        self._engine_factory = factory

    async def start(self) -> tuple[str, int]:
        """启动服务器,返回 (host, bound_port)。"""
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        sock = self._server.sockets[0]
        return sock.getsockname()[0], sock.getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    await self._send(writer, {"type": "error", "error": "invalid json"})
                    continue
                await self._dispatch(msg, writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _dispatch(self, msg: dict, writer: asyncio.StreamWriter) -> None:
        mtype = msg.get("type")
        if mtype == "status":
            await self._send(writer, {"type": "status", **self.state.snapshot()})
            return
        if mtype == "query":
            await self._handle_query(msg, writer)
            return
        await self._send(writer, {"type": "error", "error": f"unknown type: {mtype}"})

    async def _handle_query(self, msg: dict, writer: asyncio.StreamWriter) -> None:
        if self._engine_factory is None:
            await self._send(writer, {"type": "error", "error": "no engine factory configured"})
            return
        prompt = msg.get("prompt", "")
        model = msg.get("model")
        engine = self._engine_factory(prompt, model)

        def on_event(event: dict) -> None:
            try:
                asyncio.ensure_future(self._send(writer, {"type": "event", "event": _safe(event)}))
            except Exception:
                pass

        worker_id = self.registry.spawn(engine, prompt, on_event=on_event)
        try:
            await self.registry.join(worker_id)
            await self._send(writer, {"type": "done", "worker_id": worker_id})
        except Exception as e:
            await self._send(writer, {"type": "error", "error": str(e), "worker_id": worker_id})

    async def _send(self, writer: asyncio.StreamWriter, obj: dict) -> None:
        try:
            writer.write((json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception:
            pass


def _safe(obj: Any) -> Any:
    """事件对象转 JSON 安全(对应原版 sdkMessageAdapter 序列化)。"""
    try:
        json.dumps(obj, default=str)
        return obj
    except (TypeError, ValueError):
        return str(obj)


async def run_daemon(engine_factory, *, host: str | None = None, port: int | None = None) -> tuple[str, int]:
    """启动 daemon。engine_factory(prompt, model) -> QueryEngine。返回 (host, port)。"""
    server = DaemonServer(host=host, port=port)
    server.set_engine_factory(engine_factory)
    h, p = await server.start()
    # 持续运行(由调用方决定何时 stop)
    return h, p
