"""记忆扫描 + frontmatter 解析。对应原版 src/memdir/memoryScan.ts。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from ccp.services.memdir.memory_types import parse_memory_type
from ccp.services.memdir.paths import ENTRYPOINT_NAME

MAX_MEMORY_FILES = 200
FRONTMATTER_MAX_LINES = 30


@dataclass
class MemoryHeader:
    filename: str
    file_path: str
    mtime_ms: int
    description: str | None
    type: str | None


def parse_frontmatter(content: str) -> dict:
    """对应原版 parseFrontmatter。解析 YAML frontmatter(简化:键: 值 行)。

    仅支持扁平 key: value(记忆 frontmatter 只有 name/description/type 三字段,够用)。
    """
    fm: dict = {}
    if not content.startswith("---"):
        return fm
    # 找结束 ---
    lines = content.split("\n")
    if not lines or lines[0].strip() != "---":
        return fm
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return fm
    for line in lines[1:end]:
        if ":" in line:
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip()
    return fm


def scan_memory_files(memory_dir: str) -> list[MemoryHeader]:
    """对应原版 scanMemoryFiles。读 .md(排除 MEMORY.md),解析 frontmatter,
    按 mtime 倒序,截 200。任何错误返回 []。"""
    base = Path(memory_dir)
    if not base.exists():
        return []
    out: list[MemoryHeader] = []
    try:
        files = list(base.rglob("*.md"))
    except OSError:
        return []
    for fp in files:
        try:
            if fp.name == ENTRYPOINT_NAME:
                continue
            stat = fp.stat()
            # 只读前 30 行
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                head = "".join(f.readline() for _ in range(FRONTMATTER_MAX_LINES))
            fm = parse_frontmatter(head)
            out.append(MemoryHeader(
                filename=str(fp.relative_to(base)),
                file_path=str(fp),
                mtime_ms=int(stat.st_mtime * 1000),
                description=fm.get("description"),
                type=parse_memory_type(fm.get("type")),
            ))
        except OSError:
            continue
    out.sort(key=lambda h: h.mtime_ms, reverse=True)
    return out[:MAX_MEMORY_FILES]


def format_memory_manifest(memories: list[MemoryHeader]) -> str:
    """对应原版 formatMemoryManifest。每行 `- [type] filename (ISO): description`。"""
    import datetime

    lines: list[str] = []
    for m in memories:
        parts = ["-"]
        if m.type:
            parts.append(f"[{m.type}]")
        parts.append(m.filename)
        ts = datetime.datetime.fromtimestamp(m.mtime_ms / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
        parts.append(f"({ts})")
        line = " ".join(parts)
        if m.description:
            line += f": {m.description}"
        lines.append(line)
    return "\n".join(lines)
