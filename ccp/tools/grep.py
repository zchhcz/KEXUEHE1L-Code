"""Grep 工具。对应原版 packages/builtin-tools/src/tools/GrepTool/。

内容搜索(基于 ripgrep 的等价实现:用 Python re 引擎)。
支持正则、glob/type 过滤、output_mode(content/files_with_matches/count)、
-A/-B/-C 上下文、multiline、head_limit。
"""

from __future__ import annotations

import os
import re

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import GREP_TOOL_NAME
from ccp.tools.common import MAX_RESULT_SIZE_GREP, truncate_output

# 文件类型 -> 扩展名映射(对应原版 ripgrep --type)
TYPE_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "js": (".js", ".jsx", ".mjs", ".cjs"),
    "ts": (".ts", ".tsx", ".mts", ".cts"),
    "py": (".py", ".pyi"),
    "rust": (".rs",),
    "go": (".go",),
    "java": (".java",),
    "c": (".c", ".h"),
    "cpp": (".cpp", ".cc", ".cxx", ".hpp", ".h"),
    "cs": (".cs",),
    "rb": (".rb",),
    "php": (".php",),
    "swift": (".swift",),
    "kt": (".kt", ".kts"),
    "md": (".md", ".markdown"),
    "json": (".json",),
    "yaml": (".yaml", ".yml"),
    "toml": (".toml",),
    "html": (".html", ".htm"),
    "css": (".css",),
    "sh": (".sh", ".bash"),
}


class GrepInput(BaseModel):
    pattern: str = Field(..., description="The regular expression to search for.")
    path: str | None = Field(None, description="File or directory to search in. Defaults to cwd.")
    glob: str | None = Field(None, description='Glob pattern to filter files (e.g. "*.js").')
    type: str | None = Field(None, description='File type to search (e.g. "js", "py").')
    output_mode: str | None = Field("files_with_matches", description='content|files_with_matches|count')
    i: bool | None = Field(False, description="Case insensitive search.")
    n: bool | None = Field(True, description="Show line numbers.")
    context: int | None = Field(None, description="Lines of context before and after match (-C).")
    A: int | None = Field(None, description="Lines after match.")
    B: int | None = Field(None, description="Lines before match.")
    o: bool | None = Field(False, description="Only print the matched (non-empty) parts.")
    multiline: bool | None = Field(False, description="Enable multiline matching (. matches newlines).")
    head_limit: int | None = Field(250, description="Limit output to first N entries.")


_GREP_PROMPT = """\
A powerful search tool (ripgrep-equivalent).

Usage:
- ALWAYS use Grep for search tasks. NEVER invoke `grep` or `rg` as a Bash command.
- Supports full regex syntax (e.g. "log.*Error", "function\\s+\\w+").
- Filter files with `glob` (e.g. "*.js") or `type` (e.g. "js", "py", "rust").
- Output modes: "content" shows matching lines, "files_with_matches" (default) shows paths, "count" shows counts.
- Use multiline: true for patterns spanning lines (e.g. `struct \\{[\\s\\S]*?field`).
- Literal braces need escaping (use `interface\\{\\}` to find `interface{}`).
"""


class GrepTool(Tool):
    name = GREP_TOOL_NAME
    input_schema = GrepInput
    max_result_size_chars = MAX_RESULT_SIZE_GREP

    async def description(self, input_: dict, options: dict) -> str:
        return "Search file contents with a regex"

    async def prompt(self) -> str:
        return _GREP_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        # Grep 只读无副作用,可并行(S7 修复,对齐原版 GrepTool.isConcurrencySafe)
        return True

    def is_search_or_read_command(self, input_: dict) -> dict:
        return {"isSearch": True, "isRead": False}

    def validate_input(self, input_: dict) -> ValidationResult:
        if not (input_ or {}).get("pattern"):
            return ValidationResult.fail("pattern is required")
        mode = (input_ or {}).get("output_mode", "files_with_matches")
        if mode not in ("content", "files_with_matches", "count"):
            return ValidationResult.fail(f"invalid output_mode: {mode}")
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
        path = args.get("path") or os.getcwd()
        path = os.path.expanduser(path)
        glob_filter = args.get("glob")
        type_filter = args.get("type")
        output_mode = args.get("output_mode", "files_with_matches")
        case_insensitive = args.get("i", False)
        show_lines = args.get("n", True)
        context_c = args.get("context")
        after = args.get("A") or (context_c or 0)
        before = args.get("B") or (context_c or 0)
        only_match = args.get("o", False)
        multiline = args.get("multiline", False)
        head_limit = args.get("head_limit", 250)

        flags = re.IGNORECASE if case_insensitive else 0
        if multiline:
            flags |= re.DOTALL
        try:
            regex = re.compile(pattern, flags)
        except re.error as e:
            return ToolResult(data=f"Invalid regex: {e}")

        files = _collect_files(path, glob_filter, type_filter)
        if not files:
            return ToolResult(data="No files to search.")

        results = []  # (file, [matches])
        total_matches = 0
        for fpath in files:
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
            except Exception:
                continue
            file_matches = []
            for lineno, line in enumerate(lines, 1):
                line_s = line.rstrip("\n")
                if regex.search(line_s):
                    if only_match:
                        for m in regex.finditer(line_s):
                            file_matches.append((lineno, m.group(0), []))
                    else:
                        ctx_lines = _context_lines(lines, lineno - 1, before, after)
                        file_matches.append((lineno, line_s, ctx_lines))
                    total_matches += 1
            if file_matches:
                results.append((fpath, file_matches))
            if total_matches > head_limit * 4:
                break

        return ToolResult(data=_format_grep(results, output_mode, show_lines, head_limit))


def _collect_files(path: str, glob_filter: str | None, type_filter: str | None) -> list[str]:
    """收集待搜索文件。"""
    files: list[str] = []
    type_exts = TYPE_EXTENSIONS.get(type_filter) if type_filter else None

    def _accept(name: str) -> bool:
        if type_exts and not name.endswith(type_exts):
            return False
        if glob_filter and not fnmatch_path(name, glob_filter):
            return False
        return True

    if os.path.isfile(path):
        files = [path]
    elif os.path.isdir(path):
        for root, dirs, fs in os.walk(path):
            # 跳过常见忽略目录
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "__pycache__", "dist", "build")]
            for name in fs:
                if _accept(name):
                    files.append(os.path.join(root, name))
    return files


def fnmatch_path(name: str, pattern: str) -> bool:
    import fnmatch

    return fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(name, "**/" + pattern)


def _context_lines(lines: list[str], idx: int, before: int, after: int) -> list:
    out = []
    start = max(0, idx - before)
    end = min(len(lines), idx + after + 1)
    for i in range(start, end):
        out.append((i + 1, lines[i].rstrip("\n"), i == idx))
    return out


def _format_grep(results, output_mode: str, show_lines: bool, head_limit: int) -> str:
    if output_mode == "count":
        lines = [f"{f}: {len(m)}" for f, m in results]
        return truncate_output("\n".join(lines[:head_limit]), MAX_RESULT_SIZE_GREP)
    if output_mode == "files_with_matches":
        lines = [f for f, _ in results]
        return truncate_output("\n".join(lines[:head_limit]), MAX_RESULT_SIZE_GREP) or "No matches."
    # content mode
    out = []
    shown = 0
    for fpath, matches in results:
        if shown >= head_limit:
            out.append(f"... [truncated at {head_limit} entries]")
            break
        for lineno, text, ctx in matches:
            if shown >= head_limit:
                break
            if ctx:
                for cl, ct, is_match in ctx:
                    prefix = f"{fpath}:{cl}:" if show_lines else f"{fpath}:"
                    marker = ">" if is_match else " "
                    out.append(f"{marker} {prefix}{ct}")
            else:
                prefix = f"{fpath}:{lineno}:" if show_lines else f"{fpath}:"
                out.append(f"{prefix}{text}")
            shown += 1
    return truncate_output("\n".join(out), MAX_RESULT_SIZE_GREP) or "No matches."
