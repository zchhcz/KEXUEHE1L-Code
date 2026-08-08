"""Glob 工具。对应原版 packages/builtin-tools/src/tools/GlobTool/。

文件模式匹配,返回按修改时间排序的路径。
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import GLOB_TOOL_NAME
from ccp.tools.common import MAX_RESULT_SIZE_GLOB, read_cwd


class GlobInput(BaseModel):
    pattern: str = Field(..., description="The glob pattern to match files against (e.g. **/*.py, src/**/*.ts).")
    path: str | None = Field(None, description="The directory to search in. Defaults to cwd.")


_GLOB_PROMPT = """\
Fast file pattern matching. Supports glob patterns like `**/*.js` or `src/**/*.ts`.

Usage:
- Returns matching file paths sorted by modification time (most recent first).
- `**` matches any depth; `*` matches within a single path segment.
- Omit the `path` to search the current working directory.
- Use this to find files by name pattern; for content search use Grep.
"""


class GlobTool(Tool):
    name = GLOB_TOOL_NAME
    input_schema = GlobInput
    max_result_size_chars = MAX_RESULT_SIZE_GLOB

    async def description(self, input_: dict, options: dict) -> str:
        return "Find files matching a glob pattern"

    async def prompt(self) -> str:
        return _GLOB_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        # Glob 只读无副作用,可并行(S7 修复,对齐原版 GlobTool.isConcurrencySafe)
        return True

    def is_search_or_read_command(self, input_: dict) -> dict:
        return {"isSearch": True, "isRead": False, "isList": True}

    def validate_input(self, input_: dict) -> ValidationResult:
        if not (input_ or {}).get("pattern"):
            return ValidationResult.fail("pattern is required")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        pattern = args["pattern"]
        base = args.get("path") or read_cwd(context)
        base = os.path.expanduser(base)

        if not os.path.isdir(base):
            return ToolResult(data=f"Directory does not exist: {base}")

        # 用 pathlib 递归 glob
        p = Path(base)
        # 规范化 pattern:把 \ 转成 /,支持 ** 递归
        norm = pattern.replace("\\", "/")
        matched = list(p.glob(norm))

        # 若 pathlib glob 未匹配且 pattern 含 **,用 fnmatch 兜底遍历
        if not matched and "**" in norm:
            matched = []
            for root, _dirs, files in os.walk(base):
                for name in files:
                    full = os.path.join(root, name)
                    rel = os.path.relpath(full, base).replace("\\", "/")
                    if fnmatch.fnmatch(rel, norm.replace("**/", "*")) or fnmatch.fnmatch(rel, norm):
                        matched.append(Path(full))

        # 去重 + 按修改时间排序(最新在前)
        seen = set()
        unique = []
        for m in matched:
            key = str(m.resolve())
            if key not in seen:
                seen.add(key)
                unique.append(m)
        unique.sort(key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True)

        if not unique:
            return ToolResult(data="No files matched the pattern.")

        out = "\n".join(str(m) for m in unique)
        from ccp.tools.common import truncate_output

        return ToolResult(data=truncate_output(out, self.max_result_size_chars))
