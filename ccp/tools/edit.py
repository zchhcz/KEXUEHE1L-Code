"""Edit 工具。对应原版 packages/builtin-tools/src/tools/FileEditTool/。

精确字符串替换:old_string 必须在文件中唯一出现(除非 replace_all=true)。
写前要求已 Read 过该文件;若文件自上次 Read 后被改动则报错(防覆盖意外变更)。
"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import FILE_EDIT_TOOL_NAME
from ccp.tools.common import apply_result_budget, read_cwd

FILE_UNEXPECTEDLY_MODIFIED_ERROR = (
    "File has been unexpectedly modified. Read it again before attempting to write it."
)


class EditInput(BaseModel):
    file_path: str = Field(..., description="The absolute path to the file to modify.")
    old_string: str = Field(..., description="The text to replace. Must match exactly, including indentation.")
    new_string: str = Field(..., description="The text to replace it with (must be different from old_string).")
    replace_all: bool | None = Field(
        False, description="Replace all occurrences of old_string instead of just the first."
    )


_EDIT_PROMPT = """\
Performs exact string replacements in files.

Usage:
- You must have read the file at least once before editing it.
- The `old_string` must match the file content exactly, including whitespace and indentation. Strip the Read line prefix (line number + tab) before matching.
- `old_string` must be unique in the file unless `replace_all` is true; otherwise the edit fails.
- To create a new file, use the Write tool. To make multiple distinct edits, call Edit multiple times.
- After editing, the file state is tracked; if it is modified externally before your next edit, you'll be asked to re-read it.
"""


class EditTool(Tool):
    name = FILE_EDIT_TOOL_NAME
    input_schema = EditInput
    max_result_size_chars = 100_000  # 对齐原版 FileEditTool(见 Problem.md S2)

    async def description(self, input_: dict, options: dict) -> str:
        return "Edit a file with exact string replacement"

    async def prompt(self) -> str:
        return _EDIT_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return False

    def validate_input(self, input_: dict) -> ValidationResult:
        fp = (input_ or {}).get("file_path", "")
        old = (input_ or {}).get("old_string")
        new = (input_ or {}).get("new_string")
        if not fp:
            return ValidationResult.fail("file_path is required")
        if old is None or new is None:
            return ValidationResult.fail("old_string and new_string are required")
        if old == "":
            # 空 old_string 会使 content.replace("", new, 1) 在开头插入,产生意外结果(见 Problem.md L3)
            return ValidationResult.fail("old_string must not be empty")
        if old == new:
            return ValidationResult.fail("new_string must be different from old_string")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        file_path = args["file_path"]
        old_string = args["old_string"]
        new_string = args["new_string"]
        replace_all = args.get("replace_all", False)

        file_path = os.path.expanduser(file_path)
        if not os.path.isabs(file_path):
            file_path = os.path.join(read_cwd(context), file_path)

        if not os.path.exists(file_path):
            return ToolResult(data=f"File does not exist: {file_path}")

        try:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"Error reading file: {e}")

        # 校验文件自上次 Read 未被改动
        if not _verify_file_state(context, file_path, content):
            return ToolResult(data=FILE_UNEXPECTEDLY_MODIFIED_ERROR)

        count = content.count(old_string)
        if count == 0:
            return ToolResult(
                data=f"old_string not found in {file_path}. Ensure it matches exactly, including whitespace."
            )
        if count > 1 and not replace_all:
            return ToolResult(
                data=f"old_string is not unique in {file_path} (found {count} occurrences). "
                "Provide more context to make it unique, or set replace_all=true."
            )

        new_content = content.replace(old_string, new_string) if replace_all else content.replace(old_string, new_string, 1)

        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(new_content)
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"Error writing file: {e}")

        _track_file_state(context, file_path, new_content)
        occurrences = "all occurrences" if replace_all else "1 occurrence"
        msg = f"Edited {file_path} ({occurrences} replaced)."
        budgeted, _meta = apply_result_budget(msg, self.max_result_size_chars, tool_name=self.name)
        return ToolResult(data=budgeted)


def _verify_file_state(context: ToolUseContext, path: str, content: str) -> bool:
    """校验文件自上次 Read/Write 后未被外部改动。对应原版 readFileState 校验。

    语义(对齐原版 FileEditTool,见 Problem.md S3):
    - 无缓存机制(cache is None)-> 降级放行(无法校验)。
    - 未 Read/Write 过该文件(prev is None)-> 拒绝,强制先 Read(原版 !lastRead -> throw)。
    - mtime 未变 -> 放行(快路径)。
    - mtime 变了 -> 内容全量比对,一致才放行(容忍 touch/元数据改动),否则拒绝。"""
    import hashlib

    cache = getattr(context, "read_file_state", None)
    if cache is None:
        return True  # 无缓存机制则不强制校验(降级模式)
    prev = cache.get(path) if isinstance(cache, dict) else None
    if prev is None:
        # 未 Read 过则拒绝(强制先 Read,对应原版 !lastRead -> throw)
        return False
    prev_ts = prev.get("timestamp") if isinstance(prev, dict) else None
    try:
        cur_ts = os.stat(path).st_mtime_ns
    except OSError:
        cur_ts = None
    # mtime 未变 -> 放行(快路径)
    if prev_ts is not None and cur_ts is not None and prev_ts == cur_ts:
        return True
    # mtime 变了(或无 mtime):内容全量比对,一致才放行
    prev_hash = prev.get("hash") if isinstance(prev, dict) else None
    if prev_hash is None:
        return False  # 无 hash 可比 -> 保守拒绝
    cur_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return prev_hash == cur_hash


def _track_file_state(context: ToolUseContext, path: str, content: str) -> None:
    """记录文件状态(写后)。存 mtime_ns + 内容 hash,供下次 Edit/Write 校验。"""
    import hashlib

    cache = getattr(context, "read_file_state", None)
    if cache is None:
        return
    try:
        ts = os.stat(path).st_mtime_ns
    except OSError:
        ts = None
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    try:
        cache[path] = {"content": content, "hash": digest, "timestamp": ts}  # type: ignore[index]
    except Exception:
        pass
