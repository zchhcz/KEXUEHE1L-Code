"""Analytics / 遥测子系统。对应原版 src/services/analytics/ + src/services/langfuse/ + Sentry。

pluggable no-op 默认:无凭证时所有后端静默。log_event 为统一入口。
后端(env 门控):
- first_party:KEXUEHE1L_DISABLE_TELEMETRY -> off;批量发 HTTP(无凭证 no-op)
- datadog:DATADOG env -> on
- langfuse:LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY -> on;每轮 trace/span
- sentry:SENTRY_DSN -> on;捕获异常
- growthbook:特性开关,离线默认值(无 SDK,读 env CCP_FEATURE_FLAGS)

Poor Mode(KEXUEHE1L_POOR_MODE):关闭记忆提取 + 键入建议,减少并发请求。
"""

from ccp.services.analytics.config import (
    is_analytics_enabled,
    is_poor_mode,
    should_log_first_party,
)
from ccp.services.analytics.growthbook import get_feature_flag, is_feature_enabled
from ccp.services.analytics.metadata import build_event_metadata
from ccp.services.analytics.sink import (
    AnalyticsSink,
    capture_exception_sentry,
    close_sentry,
    end_langfuse_trace,
    flush_langfuse,
    init_sentry,
    log_event,
    log_event_sync,
    shutdown_langfuse,
    start_langfuse_trace,
)

__all__ = [
    "is_analytics_enabled",
    "is_poor_mode",
    "should_log_first_party",
    "log_event",
    "log_event_sync",
    "AnalyticsSink",
    "get_feature_flag",
    "is_feature_enabled",
    "build_event_metadata",
    "init_sentry",
    "close_sentry",
    "capture_exception_sentry",
    "start_langfuse_trace",
    "end_langfuse_trace",
    "flush_langfuse",
    "shutdown_langfuse",
]
