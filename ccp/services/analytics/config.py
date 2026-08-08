"""Analytics 配置 + 门控。对应原版 src/services/analytics/config.ts + sinkKillswitch.ts。"""

from __future__ import annotations

import os


def is_analytics_enabled() -> bool:
    """总开关。KEXUEHE1L_DISABLE_TELEMETRY / KEXUEHE1L_DISABLE_NON_ESSENTIAL_MODEL_CALLS 关闭。"""
    for v in ("KEXUEHE1L_DISABLE_TELEMETRY", "KEXUEHE1L_DISABLE_NON_ESSENTIAL_MODEL_CALLS"):
        if os.environ.get(v, "").lower() in ("1", "true", "yes", "on"):
            return False
    return True


def should_log_first_party() -> bool:
    """first-party event logger 是否启用。对应原版 firstPartyEventLogging 开关。"""
    return is_analytics_enabled()


def is_poor_mode() -> bool:
    """Poor Mode:关闭记忆提取 + 键入建议,减少并发请求。"""
    return os.environ.get("KEXUEHE1L_POOR_MODE", "").lower() in ("1", "true", "yes", "on")


def is_langfuse_enabled() -> bool:
    return bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))


def is_sentry_enabled() -> bool:
    return bool(os.environ.get("SENTRY_DSN"))


def is_datadog_enabled() -> bool:
    return bool(os.environ.get("DATADOG_API_KEY") or os.environ.get("DD_API_KEY"))
