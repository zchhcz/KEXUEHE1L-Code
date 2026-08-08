"""memdir 记忆子系统。对应原版 src/memdir/。

文件式记忆:`~/.claude/projects/<encoded-cwd>/memory/`,每条记忆一文件(YAML frontmatter
name/description/type + markdown body),MEMORY.md 为索引(每条一行)。
系统提示注入记忆区;findRelevantMemories 经 Sonnet 副查询按 name+description 选 ≤5 条。

模块:
- paths.py        路径解析 + 启用门控
- memory_types.py 4 类分类法(user/feedback/project/reference)+ 各提示段
- scan.py         扫描 + frontmatter 解析 + manifest
- age.py          记忆年龄/新鲜度提示
- prompt.py       buildMemoryLines / buildMemoryPrompt / loadMemoryPrompt
- find_relevant.py  Sonnet 副查询选相关记忆
"""

from ccp.services.memdir.paths import (
    get_auto_mem_path,
    get_auto_mem_entrypoint,
    is_auto_memory_enabled,
    is_auto_mem_path,
)
from ccp.services.memdir.prompt import build_memory_prompt, load_memory_prompt
from ccp.services.memdir.scan import (
    MemoryHeader,
    format_memory_manifest,
    parse_frontmatter,
    scan_memory_files,
)

__all__ = [
    "get_auto_mem_path",
    "get_auto_mem_entrypoint",
    "is_auto_memory_enabled",
    "is_auto_mem_path",
    "build_memory_prompt",
    "load_memory_prompt",
    "scan_memory_files",
    "parse_frontmatter",
    "format_memory_manifest",
    "MemoryHeader",
]
