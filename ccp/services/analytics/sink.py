"""事件 sink + log_event 统一入口。对应原版 src/services/analytics/sink.ts +
firstPartyEventLogger.ts + datadog.ts + langfuse + sentry。

无凭证时所有后端静默(no-op)。log_event 为 best-effort,永不抛。
"""

from __future__ import annotations

import asyncio
import os
import threading
from typing import Any

from ccp.services.analytics.config import (
    is_analytics_enabled,
    is_datadog_enabled,
    is_langfuse_enabled,
    is_sentry_enabled,
)
from ccp.services.analytics.metadata import build_event_metadata


class AnalyticsSink:
    """事件 sink 基类。子类实现 flush_event。"""

    def flush_event(self, event: dict) -> None:
        raise NotImplementedError


class _NoOpSink(AnalyticsSink):
    def flush_event(self, event: dict) -> None:
        pass


class FirstPartySink(AnalyticsSink):
    """对应原版 firstPartyEventLoggingExporter:批量 HTTP 发到 telemetry 端点。

    无 KEXUEHE1L_API_KEY / 禁用时 no-op。端口实现为缓冲 + 后台 flush(简化:同步丢弃)。
    """

    def __init__(self) -> None:
        self._buffer: list[dict] = []
        self._lock = threading.Lock()

    def flush_event(self, event: dict) -> None:
        with self._lock:
            self._buffer.append(event)
        # 端口简化:不实际 HTTP 上报(避免无凭证报错);真实部署可接 statsig/HTTP
        # 保留缓冲供测试/导出


class _SinkRegistry:
    def __init__(self) -> None:
        self._sinks: list[AnalyticsSink] = []
        self._initialized = False

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        if is_analytics_enabled():
            self._sinks.append(FirstPartySink())
        # langfuse/sentry/datadog 各自的捕获由独立模块做(trace/capture_exception),
        # 不走 event sink;此处仅 first-party 事件流。

    def log(self, event: dict) -> None:
        if not is_analytics_enabled():
            return
        self._ensure_init()
        for s in self._sinks:
            try:
                s.flush_event(event)
            except Exception:
                pass


_REGISTRY = _SinkRegistry()


def log_event_sync(name: str, properties: dict | None = None) -> None:
    """同步记录事件。对应原版 logEvent(name, properties)。best-effort,永不抛。"""
    if not is_analytics_enabled():
        return
    try:
        event = {
            "name": name,
            "properties": properties or {},
            "metadata": build_event_metadata(),
        }
        _REGISTRY.log(event)
    except Exception:
        pass


async def log_event(name: str, properties: dict | None = None) -> None:
    """异步记录事件。"""
    log_event_sync(name, properties)


# ============================================================================
# langfuse trace 包装(对应原版 src/services/langfuse/)
# ============================================================================
# langfuse 4.x SDK(OTel-based):Langfuse(public_key, secret_key) 单例 +
# start_observation(name, as_type, input, metadata) 返回 span(.update/.end)。
# 无凭证/无 SDK 时 no-op,主会话不受影响。
_LANGFUSE_CLIENT = None  # 模块单例(惰性初始化)


def _get_langfuse_client():
    """惰性初始化 langfuse 客户端(有凭证时)。无凭证/失败返回 None。"""
    global _LANGFUSE_CLIENT
    if _LANGFUSE_CLIENT is not None:
        return _LANGFUSE_CLIENT
    if not is_langfuse_enabled():
        return None
    try:
        import os

        from langfuse import Langfuse  # type: ignore

        _LANGFUSE_CLIENT = Langfuse(
            public_key=os.environ.get("LANGFUSE_PUBLIC_KEY"),
            secret_key=os.environ.get("LANGFUSE_SECRET_KEY"),
            host=os.environ.get("LANGFUSE_HOST"),  # 可选自托管
        )
        return _LANGFUSE_CLIENT
    except Exception:
        return None


class LangfuseSpan:
    """langfuse span 句柄。包装真实 SDK span;无 langfuse 时 no-op。

    对应原版 LangfuseSpan(OTel span 句柄)。原版 createTrace 返回 root agent
    observation;recordLLMObservation/recordToolObservation 在其下建子 observation。
    端口简化:单层 span(set_attribute 累积 metadata,end 提交)。"""

    def __init__(self, name: str, *, trace=None) -> None:
        self.name = name
        self._trace = trace  # 真实 SDK observation(或 None=no-op)
        self._attrs: dict[str, Any] = {}
        self._ended = False

    def set_attribute(self, key: str, value: Any) -> None:
        self._attrs[key] = value
        if self._trace is not None:
            try:
                # langfuse span.update 累积 metadata
                self._trace.update(metadata={**self._attrs})
            except Exception:
                pass

    def end(self) -> None:
        if self._ended:
            return
        self._ended = True
        if self._trace is not None:
            try:
                self._trace.end()
            except Exception:
                pass


def start_langfuse_trace(
    name: str,
    *,
    session_id: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    input_: Any = None,
    query_source: str | None = None,
) -> LangfuseSpan | None:
    """开启一个 trace(root agent observation)。无 langfuse 凭证返回 None。

    对应原版 createTrace:root span as_type='agent',metadata 含 provider/model/
    querySource,setAttribute TRACE_SESSION_ID。"""
    client = _get_langfuse_client()
    if client is None:
        return None
    try:
        metadata: dict[str, Any] = {}
        if provider:
            metadata["provider"] = provider
        if model:
            metadata["model"] = model
        if query_source:
            metadata["querySource"] = query_source
        trace = client.start_observation(
            name=name or "agent-run",
            as_type="agent",
            input=input_,
            metadata=metadata or None,
        )
        span = LangfuseSpan(name, trace=trace)
        if session_id:
            span.set_attribute("session_id", session_id)
        return span
    except Exception:
        return None


def end_langfuse_trace(
    span: LangfuseSpan | None,
    *,
    output: Any = None,
    status: str | None = None,  # 'interrupted' | 'error' | None
) -> None:
    """结束 trace。对应原版 endTrace:output 更新 + level(WARNING/ERROR)。"""
    if span is None:
        return
    try:
        if span._trace is not None:
            update: dict[str, Any] = {}
            if output is not None:
                update["output"] = output
            if status == "interrupted":
                update["level"] = "WARNING"
            elif status == "error":
                update["level"] = "ERROR"
            if update:
                span._trace.update(**update)
        span.end()
    except Exception:
        pass


def flush_langfuse() -> None:
    """flush langfuse 批处理(对应原版 flushLangfuse)。best-effort。"""
    if _LANGFUSE_CLIENT is None:
        return
    try:
        _LANGFUSE_CLIENT.flush()
    except Exception:
        pass


def shutdown_langfuse() -> None:
    """关闭 langfuse(对应原版 shutdownLangfuse)。best-effort。"""
    global _LANGFUSE_CLIENT
    if _LANGFUSE_CLIENT is None:
        return
    try:
        _LANGFUSE_CLIENT.flush()
    except Exception:
        pass
    _LANGFUSE_CLIENT = None


# ============================================================================
# Sentry 异常上报(对应原版 src/utils/sentry.ts)
# ============================================================================
_SENTRY_INITIALIZED = False


def init_sentry() -> bool:
    """初始化 Sentry SDK。幂等。SENTRY_DSN 未设时 no-op。
    对应原版 initSentry:beforeSend 脱敏 auth headers + ignoreErrors 网络错误。"""
    global _SENTRY_INITIALIZED
    if _SENTRY_INITIALIZED:
        return True
    dsn = os.environ.get("SENTRY_DSN")
    if not dsn:
        return False
    try:
        import sentry_sdk  # type: ignore

        sensitive = {"authorization", "x-api-key", "cookie", "set-cookie"}

        def _before_send(event):
            # 脱敏 request headers 中的敏感字段(对应原版 beforeSend)
            try:
                headers = event.get("request", {}).get("headers", {})
                for k in list(headers):
                    if k.lower() in sensitive:
                        del headers[k]
            except Exception:
                pass
            return event

        sentry_sdk.init(
            dsn=dsn,
            environment=os.environ.get("NODE_ENV", "development"),
            max_breadcrumbs=20,
            sample_rate=1.0,
            before_send=_before_send,
            ignore_errors=[
                "ECONNREFUSED", "ECONNRESET", "ENOTFOUND", "ETIMEDOUT",
                "AbortError", "The user aborted a request", "CancelError",
            ],
        )
        _SENTRY_INITIALIZED = True
        return True
    except Exception:
        return False


def capture_exception_sentry(exc: BaseException, context: dict | None = None) -> None:
    """对应原版 captureException(error, context)。未初始化时 no-op。"""
    if not _SENTRY_INITIALIZED:
        return
    try:
        import sentry_sdk  # type: ignore

        if context:
            sentry_sdk.set_extras(context)
        sentry_sdk.capture_exception(exc)
    except Exception:
        pass


def close_sentry(timeout_ms: int = 2000) -> None:
    """flush + 关闭 Sentry(对应原版 closeSentry)。best-effort。"""
    if not _SENTRY_INITIALIZED:
        return
    try:
        import sentry_sdk  # type: ignore

        sentry_sdk.flush(timeout=timeout_ms)
    except Exception:
        pass


def flush_datadog_metric(name: str, value: float, *, tags: dict | None = None) -> None:
    """对应原版 datadog metrics。无 DATADOG_API_KEY no-op。"""
    if not is_datadog_enabled():
        return
    # 端口简化:不实际发 distribution;真实部署接 datadog API
    try:
        log_event_sync("datadog_metric", {"name": name, "value": value, "tags": tags or {}})
    except Exception:
        pass
