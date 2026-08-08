"""Denial tracking。对应原版 src/utils/permissions/denialTracking.ts。

追踪连续拒绝/总拒绝数,达到上限后强制改策略(回退到询问 / headless 中止)。
DENIAL_LIMITS = {maxConsecutive: 3, maxTotal: 20}。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DenialTrackingState:
    consecutive_denials: int = 0
    total_denials: int = 0


DENIAL_LIMITS = {"maxConsecutive": 3, "maxTotal": 20}


def create_denial_tracking_state() -> DenialTrackingState:
    return DenialTrackingState()


def record_deny(state: DenialTrackingState) -> DenialTrackingState:
    """记录一次拒绝:consecutive+1, total+1。对应原版 recordDenial。"""
    return DenialTrackingState(
        consecutive_denials=state.consecutive_denials + 1,
        total_denials=state.total_denials + 1,
    )


def record_success(state: DenialTrackingState) -> DenialTrackingState:
    """记录一次成功:consecutive 清零(total 不变)。对应原版 recordSuccess。"""
    if state.consecutive_denials == 0:
        return state
    return DenialTrackingState(
        consecutive_denials=0,
        total_denials=state.total_denials,
    )


def should_fallback_to_prompting(state: DenialTrackingState) -> bool:
    """是否达到上限需要强制改策略。对应原版 shouldFallbackToPrompting。"""
    return (
        state.consecutive_denials >= DENIAL_LIMITS["maxConsecutive"]
        or state.total_denials >= DENIAL_LIMITS["maxTotal"]
    )


def denial_warning_message(state: DenialTrackingState) -> str:
    """达到上限时的警告文案。对应原版 handleDenialLimitExceeded 的 warning。"""
    hit_total = state.total_denials >= DENIAL_LIMITS["maxTotal"]
    if hit_total:
        return f"{state.total_denials} actions were blocked this session. Please review the transcript before continuing."
    return f"{state.consecutive_denials} consecutive actions were blocked. Please review the transcript before continuing."


# 拒绝后给模型的引导文案。对应原版 DENIAL_WORKAROUND_GUIDANCE。
DENIAL_WORKAROUND_GUIDANCE = (
    "IMPORTANT: You *may* attempt to accomplish this action using other tools available to you. "
    "But you *should not* attempt to work around this denial in malicious ways, such as by using "
 "the Bash tool to write a script that performs the action. Try a different approach or report "
    "the limitation to complete your task."
)
