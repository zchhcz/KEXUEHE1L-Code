"""autoDream 运行器 + 门控。对应原版 src/services/autoDream/autoDream.ts + config.ts。

自动 auto-dream:后台 forked agent(受限工具,maxTurns=20),经时间(24h)+ 会话(5)门控。
手动 /dream 见 prompts.build_dream_command_prompt(主循环全工具)。
"""

from __future__ import annotations

import os
from typing import Any

from ccp.services.auto_dream.consolidation_lock import (
    list_sessions_touched_since,
    read_last_consolidated_at,
    rollback_consolidation_lock,
    try_acquire_consolidation_lock,
)
from ccp.services.auto_dream.prompts import build_consolidation_prompt
from ccp.services.extract_memories.can_use_tool import create_auto_mem_can_use_tool
from ccp.services.memdir.paths import get_auto_mem_path, is_auto_memory_enabled

# 默认门控
DEFAULT_MIN_HOURS = 24
DEFAULT_MIN_SESSIONS = 5
SESSION_SCAN_INTERVAL_S = 600  # 10min
_DREAM_MAX_TURNS = 20
_DREAM_ALLOWED_TOOLS = ["Read", "Grep", "Glob", "Bash", "Edit", "Write"]

# 会话扫描节流状态(进程内)
_last_session_scan_at: float = 0.0


def is_auto_dream_enabled() -> bool:
    """对应原版 isAutoDreamEnabled。settings.autoDreamEnabled 或默认 off。"""
    if os.environ.get("KEXUEHE1L_DISABLE_AUTO_DREAM", "").lower() in ("1", "true", "yes", "on"):
        return False
    return os.environ.get("CCP_AUTO_DREAM_ENABLED", "").lower() in ("1", "true", "yes", "on")


def _gate_open(memory_dir: str, transcript_dir: str, *, now: float) -> tuple[bool, str]:
    """对应原版 runAutoDream 门控序列。返回 (是否通过, 原因)。"""
    if not is_auto_memory_enabled():
        return False, "auto-memory disabled"
    if not is_auto_dream_enabled():
        return False, "auto-dream disabled"
    global _last_session_scan_at
    last_at = read_last_consolidated_at(memory_dir)
    hours_since = (now - last_at) / 3600.0
    if hours_since < DEFAULT_MIN_HOURS:
        return False, f"time gate: {hours_since:.1f}h < {DEFAULT_MIN_HOURS}h"
    if now - _last_session_scan_at < SESSION_SCAN_INTERVAL_S:
        return False, "scan throttle"
    _last_session_scan_at = now
    sessions = list_sessions_touched_since(transcript_dir, last_at)
    if len(sessions) < DEFAULT_MIN_SESSIONS:
        return False, f"session gate: {len(sessions)} < {DEFAULT_MIN_SESSIONS}"
    return True, "open"


async def run_auto_dream(context: Any) -> str:
    """对应原版 runAutoDream。后台 forked agent 整合记忆。返回状态摘要。"""
    import time

    cwd = getattr(context, "cwd", None) or os.getcwd()
    memory_dir = get_auto_mem_path(cwd)
    from ccp.session.storage import _claude_home, _encode_cwd

    transcript_dir = str(_claude_home() / "projects" / _encode_cwd(cwd))
    now = time.time()
    open_, reason = _gate_open(memory_dir, transcript_dir, now=now)
    if not open_:
        return f"auto-dream skipped: {reason}"

    prior = try_acquire_consolidation_lock(memory_dir)
    if prior is None:
        return "auto-dream skipped: consolidation lock held"

    runner = getattr(context, "agent_runner", None)
    if runner is None:
        return "auto-dream skipped: no agent runner"

    sessions = list_sessions_touched_since(
        transcript_dir, prior, exclude_session_id=getattr(context, "session_id", None)
    )
    extra = (
        "**Tool constraints for this run:** Bash is restricted to read-only commands (ls, find, "
        "grep, cat, stat, wc, head, tail). Anything that writes or modifies state will be denied.\n\n"
        f"Sessions since last consolidation ({len(sessions)}):\n"
        + "\n".join(f"- {s}" for s in sessions)
    )
    prompt = build_consolidation_prompt(memory_dir, transcript_dir, extra)
    can_use = create_auto_mem_can_use_tool(memory_dir, cwd)
    try:
        report = await runner(
            prompt=prompt,
            subagent_type=None,
            model=None,
            run_in_background=False,
            parent_context=context,
            on_progress=None,
            allowed_tools=_DREAM_ALLOWED_TOOLS,
            can_use_tool=can_use,
            max_turns=_DREAM_MAX_TURNS,
        )
        return str(report) if report else "auto-dream completed (no output)"
    except Exception as e:
        # P5-12 修复:失败时回退锁 mtime 到 prior,否则锁 mtime 卡在 acquire 时刻
        # (now),下次 _gate_open 的 24h 门控恒不通过(一次失败=24h 后才能再试)
        rollback_consolidation_lock(memory_dir, prior)
        return f"auto-dream failed: {e}"
