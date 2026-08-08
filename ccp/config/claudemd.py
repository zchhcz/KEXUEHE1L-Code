"""CLAUDE.md 多级发现与合并。对应原版 src/utils/claudemd.ts。

从 CWD 向上遍历目录树,合并各级 CLAUDE.md:
  ~/.claude/CLAUDE.md  <- 用户全局
    └── /project/CLAUDE.md  <- 项目根
          └── /project/sub/CLAUDE.md  <- 子目录
最终拼接成 memory prompt 注入系统提示。
"""

from __future__ import annotations

import os
from pathlib import Path

CLAUDE_MD_NAMES = ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md")


def load_claude_md(cwd: str) -> str | None:
    """加载并合并各级 CLAUDE.md。对应原版 loadMemoryPrompt + getClaudeMdPaths。"""
    parts: list[str] = []

    # 1. 用户全局 ~/.claude/CLAUDE.md
    global_path = Path(os.path.expanduser("~/.claude/CLAUDE.md"))
    if global_path.exists():
        parts.append(_read(global_path))

    # 2. 从 cwd 向上到根目录,收集各级 CLAUDE.md
    cwd_path = Path(cwd).resolve()
    chain: list[Path] = []
    current = cwd_path
    while True:
        for name in CLAUDE_MD_NAMES:
            p = current / name
            if p.exists():
                chain.append(p)
                # C5 修复:原 break 致同目录下 CLAUDE.md 命中后跳过 .claude/CLAUDE.md
                # /CLAUDE.local.md;原版会加载同目录全部匹配名,故不 break
        if current.parent == current:
            break
        current = current.parent

    # 从根到 cwd 顺序合并(外层在前)
    for p in reversed(chain):
        content = _read(p)
        if content:
            parts.append(content)

    if not parts:
        return None
    joined = "\n\n".join(parts)
    return f"Contents of CLAUDE.md:\n{joined}"


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""
