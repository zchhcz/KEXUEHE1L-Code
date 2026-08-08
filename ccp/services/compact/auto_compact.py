"""Auto Compact:token 阈值自动压缩。对应原版 src/services/compact/autoCompact.ts。

calculate_token_warning_state / is_auto_compact_enabled / should_auto_compact /
auto_compact_if_needed(熔断 MAX_CONSECUTIVE_AUTOCOMPACT_FAILURES=3)。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from ccp.session.messages import Message
from ccp.utils.model import get_max_output_tokens_for_model, get_context_window

# 常量(对应原版)
MAX_OUTPUT_TOKENS_FOR_SUMMARY = 20_000
AUTOCOMPACT_BUFFER_TOKENS_SMALL = 13_000
AUTOCOMPACT_BUFFER_TOKENS_LARGE = 30_000  # >= 400K eff
AUTOCOMPACT_BUFFER_TOKENS_XLARGE = 50_000  # >= 800K eff
WARNING_THRESHOLD_BUFFER_TOKENS = 20_000
MANUAL_COMPACT_BUFFER_TOKENS = 3_000
TOOL_RESULT_GROWTH_ESTIMATE = 15_000
MAX_CONSECUTIVE_AUTOCOMPACT_FAILURES = 3


@dataclass
class TokenWarningState:
    percent_left: int
    is_above_warning_threshold: bool
    is_above_error_threshold: bool
    is_above_auto_compact_threshold: bool
    is_at_blocking_limit: bool


@dataclass
class AutoCompactTrackingState:
    compacted: bool = False
    turn_counter: int = 0
    consecutive_failures: int = 0


def get_effective_context_window(model: str) -> int:
    """有效上下文窗口。对应原版 getEffectiveContextWindowSize。"""
    window = get_context_window(model)
    env_override = os.environ.get("KEXUEHE1L_AUTO_COMPACT_WINDOW")
    if env_override:
        try:
            window = min(window, int(env_override))
        except ValueError:
            pass
    reserved = min(get_max_output_tokens_for_model(model), MAX_OUTPUT_TOKENS_FOR_SUMMARY)
    return window - reserved


def get_autocompact_buffer_tokens(model: str) -> int:
    """上下文相关的 buffer。对应原版 getAutocompactBufferTokens。"""
    eff = get_effective_context_window(model)
    if eff >= 800_000:
        return AUTOCOMPACT_BUFFER_TOKENS_XLARGE
    if eff >= 400_000:
        return AUTOCOMPACT_BUFFER_TOKENS_LARGE
    return AUTOCOMPACT_BUFFER_TOKENS_SMALL


def get_auto_compact_threshold(model: str) -> int:
    """自动压缩阈值。对应原版 getAutoCompactThreshold。"""
    threshold = get_effective_context_window(model) - get_autocompact_buffer_tokens(model)
    env_pct = os.environ.get("KEXUEHE1L_AUTOCOMPACT_PCT_OVERRIDE")
    if env_pct:
        try:
            pct = float(env_pct) / 100.0
            threshold = min(threshold, int(get_effective_context_window(model) * pct))
        except ValueError:
            pass
    return threshold


def calculate_token_warning_state(token_usage: int, model: str) -> TokenWarningState:
    """对应原版 calculateTokenWarningState。

    CMP-14 修复(完整):
    - percent_left:原版返 0-100 整数,复刻返 0.0-1.0 浮点 -> 已改为 0-100 整数,
      与字段名 percent_left 语义一致;builtin.py:218 同步改为 `100 - percent_left`。
    - auto disabled 时 threshold 取 eff_window(全窗口),而非 auto_compact_threshold
      (后者在 auto disabled 时无意义,导致过早告警)。此部分已修。
    """
    eff_window = get_effective_context_window(model)
    auto_enabled = is_auto_compact_enabled()
    # CMP-14:auto disabled 时 threshold 取全窗口(对应原版 getEffectiveContextWindowSize)
    threshold = get_auto_compact_threshold(model) if auto_enabled else eff_window
    blocking_limit = eff_window - MANUAL_COMPACT_BUFFER_TOKENS
    env_blocking = os.environ.get("KEXUEHE1L_BLOCKING_LIMIT_OVERRIDE")
    if env_blocking:
        try:
            blocking_limit = int(env_blocking)
        except ValueError:
            pass
    return TokenWarningState(
        percent_left=max(0, round((1.0 - token_usage / eff_window) * 100)) if eff_window else 0,
        is_above_warning_threshold=token_usage >= threshold - WARNING_THRESHOLD_BUFFER_TOKENS,
        is_above_error_threshold=token_usage >= threshold - WARNING_THRESHOLD_BUFFER_TOKENS,
        is_above_auto_compact_threshold=auto_enabled and token_usage >= threshold,
        is_at_blocking_limit=token_usage >= blocking_limit,
    )


def is_auto_compact_enabled() -> bool:
    """对应原版 isAutoCompactEnabled。

    CMP-23 修复:原仅查 env KEXUEHE1L_DISABLE_COMPACT/KEXUEHE1L_DISABLE_AUTO_COMPACT,不查
    userConfig.autoCompactEnabled(用户 settings 开关)。增读 get_global_config。
    """
    if os.environ.get("KEXUEHE1L_DISABLE_COMPACT") or os.environ.get("KEXUEHE1L_DISABLE_AUTO_COMPACT"):
        return False
    # CMP-23:读用户全局 config 的 autoCompactEnabled(默认 True)
    try:
        from ccp.config.settings import get_global_config
        cfg = get_global_config()
        if cfg.get("autoCompactEnabled") is False:
            return False
    except Exception:
        pass
    return True


def should_auto_compact(messages: list[Message], model: str, query_source: str | None,
                        token_usage: int | None = None, snip_tokens_freed: int = 0) -> bool:
    """对应原版 shouldAutoCompact。"""
    if query_source in ("compact", "session_memory"):
        return False
    if not is_auto_compact_enabled():
        return False
    threshold = get_auto_compact_threshold(model)
    if token_usage is None:
        from ccp.services.compact.token_estimation import estimate_message_tokens
        token_usage = estimate_message_tokens(messages)
    return (token_usage - snip_tokens_freed) >= threshold


async def auto_compact_if_needed(messages: list[Message], *,
                                 client_config: Any, model: str,
                                 query_source: str | None = None,
                                 tracking: AutoCompactTrackingState | None = None,
                                 snip_tokens_freed: int = 0,
                                 transcript_path: str | None = None,
                                 cwd: str | None = None) -> dict:
    """对应原版 autoCompactIfNeeded。

    返回 {was_compacted, compaction_result, consecutive_failures}。
    """
    tracking = tracking or AutoCompactTrackingState()
    # 熔断
    if tracking.consecutive_failures >= MAX_CONSECUTIVE_AUTOCOMPACT_FAILURES:
        return {"was_compacted": False, "consecutive_failures": tracking.consecutive_failures}

    if not should_auto_compact(messages, model, query_source, snip_tokens_freed=snip_tokens_freed):
        return {"was_compacted": False, "consecutive_failures": tracking.consecutive_failures}

    # 先试 session memory compaction
    try:
        from ccp.services.compact.session_memory_compact import try_session_memory_compaction
        sm_result = await try_session_memory_compaction(
            messages, auto_compact_threshold=get_auto_compact_threshold(model),
        )
        if sm_result is not None:
            from ccp.services.compact.post_compact_cleanup import run_post_compact_cleanup
            run_post_compact_cleanup(query_source)
            tracking.consecutive_failures = 0
            return {"was_compacted": True, "compaction_result": sm_result, "consecutive_failures": 0}
    except Exception:
        pass

    # 回退传统 compact
    try:
        from ccp.services.compact.compact import compact_conversation
        result = await compact_conversation(
            messages, client_config=client_config, model=model,
            suppress_follow_up=True, is_auto_compact=True,
            transcript_path=transcript_path, cwd=cwd,
        )
        from ccp.services.compact.post_compact_cleanup import run_post_compact_cleanup
        run_post_compact_cleanup(query_source)
        tracking.consecutive_failures = 0
        return {"was_compacted": True, "compaction_result": result, "consecutive_failures": 0}
    except Exception:
        tracking.consecutive_failures += 1
        return {"was_compacted": False, "consecutive_failures": tracking.consecutive_failures}


def estimate_max_turn_growth(model: str) -> int:
    """预测单轮增长(用于预测性 autoCompact)。对应原版 estimateMaxTurnGrowth。"""
    return min(get_max_output_tokens_for_model(model), MAX_OUTPUT_TOKENS_FOR_SUMMARY) + TOOL_RESULT_GROWTH_ESTIMATE
