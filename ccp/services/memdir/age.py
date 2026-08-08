"""记忆年龄/新鲜度。对应原版 src/memdir/memoryAge.ts。"""

from __future__ import annotations

import time


def memory_age_days(mtime_ms: int, *, now_ms: int | None = None) -> int:
    """对应原版 memoryAgeDays。floor 天数,负数钳 0。"""
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    return max(0, (now - mtime_ms) // 86_400_000)


def memory_age(mtime_ms: int, *, now_ms: int | None = None) -> str:
    days = memory_age_days(mtime_ms, now_ms=now_ms)
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


def memory_freshness_text(mtime_ms: int, *, now_ms: int | None = None) -> str:
    """对应原版 memoryFreshnessText。≤1 天返回空,否则返回过期提示。"""
    days = memory_age_days(mtime_ms, now_ms=now_ms)
    if days <= 1:
        return ""
    return (
        f"This memory is {days} days old. Memories are point-in-time observations, not live "
        "state - claims about code behavior or file:line citations may be outdated. Verify "
        "against current code before asserting as fact."
    )


def memory_freshness_note(mtime_ms: int, *, now_ms: int | None = None) -> str:
    """对应原版 memoryFreshnessNote:包 <system-reminder>。"""
    text = memory_freshness_text(mtime_ms, now_ms=now_ms)
    if not text:
        return ""
    return f"<system-reminder>\n{text}\n</system-reminder>\n"
