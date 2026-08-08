"""memdir 提示组装。对应原版 src/memdir/memdir.ts(buildMemoryLines / buildMemoryPrompt / loadMemoryPrompt)。

组装系统提示的记忆区:目录说明 + 类型 + 不该存什么 + 如何存 + 何时访问 + 信任召回 +
MEMORY.md 索引内容(截 200 行 / 25KB)。
"""

from __future__ import annotations

import os

from ccp.services.memdir.memory_types import (
    MEMORY_FRONTMATTER_EXAMPLE,
    TRUSTING_RECALL_SECTION,
    TYPES_SECTION,
    WHAT_NOT_TO_SAVE_SECTION,
    WHEN_TO_ACCESS_SECTION,
)
from ccp.services.memdir.paths import (
    ENTRYPOINT_NAME,
    ensure_memory_dir_exists,
    get_auto_mem_entrypoint,
    get_auto_mem_path,
    is_auto_memory_enabled,
)

MAX_ENTRYPOINT_LINES = 200
MAX_ENTRYPOINT_BYTES = 25_000

_DIR_EXISTS_GUIDANCE = (
    "This directory already exists - write to it directly with the Write tool "
    "(do not run mkdir or check for its existence)."
)


def build_memory_lines(memory_dir: str, *, skip_index: bool = False) -> list[str]:
    """对应原版 buildMemoryLines(无 MEMORY.md 内容)。"""
    sections: list[str] = [
        "# auto memory",
        f"You have a persistent, file-based memory system at `{memory_dir}`. {_DIR_EXISTS_GUIDANCE}",
        "You should build up this memory system over time as you learn user preferences, "
        "project context, and durable facts. Each memory is one file holding one fact, with "
        "frontmatter and a body.",
        "If the user explicitly asks you to remember something, save it immediately as "
        "whichever type fits best. If they ask you to forget something, find and remove the "
        "relevant entry.",
        TYPES_SECTION,
        WHAT_NOT_TO_SAVE_SECTION,
        _how_to_save(skip_index),
        WHEN_TO_ACCESS_SECTION,
        TRUSTING_RECALL_SECTION,
        "## Memory and other forms of persistence",
        "A plan is alignment on approach for the current task. Tasks track current-conversation "
        "steps. Memory is cross-conversation: durable facts that help future sessions orient "
        "quickly.",
    ]
    return sections


def _how_to_save(skip_index: bool) -> str:
    head = "## How to save memories"
    if skip_index:
        body = (
            "Write a file in the memory directory with frontmatter (name, description, type) "
            "and the fact in the body. Rules: organize semantically not chronologically; update "
            "or remove wrong/outdated memories; check for an existing memory before writing "
            "(no duplicates)."
        )
    else:
        body = (
            "**Step 1** - write a file in the memory directory with frontmatter (name, "
            "description, type) and the fact in the body.\n"
            f"**Step 2** - add a pointer to that file in `{ENTRYPOINT_NAME}`. `{ENTRYPOINT_NAME}` "
            "is an index, not a memory - each entry should be one line, under ~150 characters: "
            "`- [Title](file.md) - one-line hook`. It has no frontmatter. Never write memory "
            "content directly into `MEMORY.md`.\n\n"
            f"Rules: keep frontmatter fields up-to-date; organize semantically not chronologically; "
            "update or remove wrong/outdated memories; no duplicates - check existing first. "
            f"`{ENTRYPOINT_NAME}` is always loaded; lines after 200 are truncated."
        )
    return f"{head}\n{body}\n\n{MEMORY_FRONTMATTER_EXAMPLE}"


def _truncate_entrypoint(content: str) -> str:
    """对应原版 truncateEntrypointContent:先截 200 行,再按字节截到 25KB 末换行。"""
    lines = content.split("\n")
    truncated_lines = False
    if len(lines) > MAX_ENTRYPOINT_LINES:
        lines = lines[:MAX_ENTRYPOINT_LINES]
        truncated_lines = True
    text = "\n".join(lines)
    truncated_bytes = False
    if len(text.encode("utf-8")) > MAX_ENTRYPOINT_BYTES:
        # 按字节截到末换行
        b = text.encode("utf-8")[:MAX_ENTRYPOINT_BYTES]
        text = b.decode("utf-8", errors="ignore").rsplit("\n", 1)[0]
        truncated_bytes = True
    if truncated_lines or truncated_bytes:
        reason = "over 200 lines" if truncated_lines else "over 25KB"
        text += (
            f"\n\n> WARNING: MEMORY.md is {reason}. Only part of it was loaded. Keep index "
            "entries to one line under ~150 chars; move detail into topic files."
        )
    return text


def _read_entrypoint(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def build_memory_prompt(cwd: str, *, skip_index: bool = False) -> str | None:
    """对应原版 buildMemoryPrompt:buildMemoryLines + MEMORY.md 内容。"""
    if not is_auto_memory_enabled():
        return None
    memory_dir = get_auto_mem_path(cwd)
    ensure_memory_dir_exists(memory_dir)
    sections = build_memory_lines(memory_dir, skip_index=skip_index)
    content = _read_entrypoint(get_auto_mem_entrypoint(cwd))
    if content.strip():
        sections.append(f"## {ENTRYPOINT_NAME}\n\n{_truncate_entrypoint(content)}")
    else:
        sections.append(
            f"## {ENTRYPOINT_NAME}\n\nYour MEMORY.md is currently empty. When you save new "
            "memories, they will appear here."
        )
    return "\n\n".join(s for s in sections if s)


def load_memory_prompt(cwd: str) -> str | None:
    """对应原版 loadMemoryPrompt(auto 路径)。供系统提示组装调用。"""
    return build_memory_prompt(cwd)
