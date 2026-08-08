"""System/User Context 注入。对应原版 src/context.ts。

- System Context:git 分支/状态/最近提交(整个会话算一次,缓存)
- User Context:合并后的 CLAUDE.md + 当前日期 -> <system-reminder> 包裹注入首条 user 消息
"""

from __future__ import annotations

import datetime
import functools
import os
import subprocess


def _is_git(cwd: str) -> bool:
    return os.path.isdir(os.path.join(cwd, ".git"))


def _run_git(args: list[str], cwd: str) -> str | None:
    try:
        r = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5
        )
        if r.returncode == 0:
            return r.stdout.strip() or None
    except Exception:
        pass
    return None


@functools.lru_cache(maxsize=1)
def get_system_context(cwd: str) -> str:
    """对应原版 System Context(memoize 缓存)。git 分支/状态/最近提交。"""
    if not _is_git(cwd):
        return ""
    branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd) or "(detached)"
    # C11 修复:--no-optional-locks 避免与 IDE git 操作抢可选锁
    status = _run_git(["status", "--short", "--no-optional-locks"], cwd) or ""
    recent = _run_git(["log", "--oneline", "-5", "--no-optional-locks"], cwd) or ""
    parts = [
        f"Current branch: {branch}",
    ]
    if status:
        parts.append(f"Status:\n{status}")
    if recent:
        parts.append(f"Recent commits:\n{recent}")
    return "\n".join(parts)


def build_user_context_reminder(cwd: str) -> str | None:
    """构造注入 user 消息的 <system-reminder>。对应原版 User Context 注入。

    包含:git 状态、当前日期、CLAUDE.md 提示。
    """
    from ccp.config.claudemd import load_claude_md

    today = datetime.date.today().isoformat()
    parts: list[str] = [
        f"Today's date is {today}.",
    ]
    sys_ctx = get_system_context(cwd)
    if sys_ctx:
        parts.append(f"gitStatus:\n{sys_ctx}")
    reminder = "\n".join(parts)
    # CLAUDE.md 已在 system prompt 的 memory 区注入,这里不重复
    return (
        f"<system-reminder>\n{reminder}\n</system-reminder>"
    )
