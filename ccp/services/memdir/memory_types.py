"""记忆类型分类法。对应原版 src/memdir/memoryTypes.ts。

4 类闭集:user / feedback / project / reference。
代码模式/架构/git 历史/文件结构明确排除(可从代码派生)。
"""

from __future__ import annotations

from typing import Literal

MemoryType = Literal["user", "feedback", "project", "reference"]
VALID_TYPES: tuple[str, ...] = ("user", "feedback", "project", "reference")


def parse_memory_type(raw: str | None) -> str | None:
    """对应原版 parseMemoryType。非法/缺失返回 None。"""
    if isinstance(raw, str) and raw in VALID_TYPES:
        return raw
    return None


# ── 各提示段(对应原版 *_SECTION 常量,个体模式)──────────────────
TYPES_SECTION = """\
## Memory types
- `user` - Who the user is. Their role, goals, preferences, and knowledge. Use these to tailor your behavior to the user.
- `feedback` - Guidance from the user about how you should approach work - both corrections and confirmed approaches. Include the *why* so you can judge edge cases later. Structure as: the rule, then **Why:** and **How to apply:** lines.
- `project` - Ongoing work, goals, initiatives, bugs, or incidents not derivable from the code or git history. Convert relative dates to absolute dates ("Thursday" -> "2026-03-05").
- `reference` - Pointers to external systems (Linear projects, Slack channels, Grafana dashboards, URLs)."""

WHAT_NOT_TO_SAVE_SECTION = """\
## What NOT to save
- Code patterns, conventions, architecture, or file paths (derivable from the code)
- Git history (derivable from git)
- Debugging solutions or fix recipes
- Anything already in CLAUDE.md
- Ephemeral task details

These exclusions apply even when the user explicitly asks you to save. If they ask you to save a PR list or activity summary, ask what was *surprising* or *non-obvious* about it and save that instead."""

WHEN_TO_ACCESS_SECTION = """\
## When to access memories
Access memories when they seem relevant or the user references prior work. You MUST access memories when the user asks you to check, recall, or remember something. If the user says to ignore memories, proceed as if MEMORY.md is empty - do not cite, compare, or mention them."""

TRUSTING_RECALL_SECTION = """\
## Before recommending from memory
A memory naming a file, function, or flag is a claim it existed when written. Verify against current state (check the file exists, grep for the function) before the user acts on the recommendation. "The memory says X exists" is not "X exists now.\""""

MEMORY_FRONTMATTER_EXAMPLE = """\
Example memory file:
```
---
name: prefers-concise-answers
description: User likes short, direct responses without preamble
type: feedback
---

The user prefers concise answers without filler.

**Why:** They've redirected verbose responses twice.
**How to apply:** Lead with the answer; skip restating the question.
```"""
