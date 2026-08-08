"""相关记忆检索。对应原版 src/memdir/findRelevantMemories.ts。

原版经 Sonnet 副查询按 name+description 选 ≤5 条文件。端口用 agent_runner(spawn_subagent)
做副查询;无 runner 时返回 [](best-effort,不阻塞主查询)。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from ccp.services.memdir.scan import MemoryHeader, format_memory_manifest, scan_memory_files

MAX_RELEVANT = 5

_SELECTOR_SYSTEM = """\
You are selecting memories that will be useful to KEXUEHE1LCode as it processes a user's query. \
You will be given the user's query and a list of available memory files with their filenames \
and descriptions.

Return a list of filenames for the memories that will clearly be useful (up to 5). Only include \
memories you are certain will be helpful based on their name and description.
- If unsure, do not include it. Be selective.
- If none are clearly useful, return an empty list.
- If a list of recently-used tools is provided, do not select memories that are usage reference \
or API documentation for those tools. DO still select memories with warnings/gotchas about those \
tools."""


async def find_relevant_memories(
    query: str,
    memory_dir: str,
    *,
    runner: Any | None = None,
    already_surfaced: set[str] | None = None,
) -> list[MemoryHeader]:
    """对应原版 findRelevantMemories。返回 ≤5 条相关记忆 header。

    runner: agent_runner(spawn_subagent)。无则返回 [](不阻塞)。
    """
    memories = scan_memory_files(memory_dir)
    if not memories:
        return []
    surfaced = already_surfaced or set()
    memories = [m for m in memories if m.file_path not in surfaced]
    if not memories:
        return []
    if runner is None:
        return []  # 无副查询能力,best-effort 跳过

    manifest = format_memory_manifest(memories)
    user_prompt = f"Query: {query}\n\nAvailable memories:\n{manifest}"
    selection_prompt = (
        f"{_SELECTOR_SYSTEM}\n\n{user_prompt}\n\n"
        'Return ONLY a JSON object: {"selected_memories": ["filename1", "filename2"]}'
    )
    try:
        report = await runner(
            prompt=selection_prompt,
            subagent_type=None,
            model=None,
            run_in_background=False,
            parent_context=None,
            on_progress=None,
        )
    except Exception:
        return []
    if not report:
        return []

    selected = _parse_selection(str(report))
    if not selected:
        return []
    # 文件名匹配回 header
    by_name = {m.filename: m for m in memories}
    out: list[MemoryHeader] = []
    for name in selected[:MAX_RELEVANT]:
        # 兼容带/不带 .md
        for key, hdr in by_name.items():
            if key == name or key == name + ".md" or key.rsplit("/", 1)[-1] == name.rsplit("/", 1)[-1]:
                if hdr not in out:
                    out.append(hdr)
                break
    return out[:MAX_RELEVANT]


def _parse_selection(text: str) -> list[str]:
    """从副查询报告里提取 selected_memories 列表。"""
    # 找 JSON
    start = text.find("{")
    if start < 0:
        return []
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(text[start : i + 1])
                except json.JSONDecodeError:
                    return []
                sel = obj.get("selected_memories", [])
                return [str(s) for s in sel] if isinstance(sel, list) else []
    return []
