"""Write 工具。对应原版 packages/builtin-tools/src/tools/FileWriteTool/。

写文件(覆盖)。写前要求已 Read 过该文件(若已存在)。
"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import FILE_WRITE_TOOL_NAME
from ccp.tools.common import apply_result_budget, read_cwd


class WriteInput(BaseModel):
    file_path: str = Field(..., description="The absolute path to the file to write.")
    content: str = Field(..., description="The content to write to the file.")


_WRITE_PROMPT = """\
Writes content to a file, overwriting any existing content.

Usage:
- The file_path must be an absolute path.
- Prefer editing an existing file to creating a new one (prevents file bloat).
- When creating a new file, ensure the directory exists; this tool creates parent directories if needed.
- This tool overwrites the entire file. To make partial changes, use the Edit tool instead.
- You must have read the file first if it already exists, to avoid clobbering unexpected changes.
"""


class WriteTool(Tool):
    name = FILE_WRITE_TOOL_NAME
    input_schema = WriteInput
    max_result_size_chars = 100_000  # 对齐原版 FileWriteTool(见 Problem.md S2)

    async def description(self, input_: dict, options: dict) -> str:
        return "Write content to a file"

    async def prompt(self) -> str:
        return _WRITE_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return False

    def is_destructive(self, input_: dict) -> bool:
        file_path = (input_ or {}).get("file_path", "")
        return os.path.exists(os.path.expanduser(file_path))

    def validate_input(self, input_: dict) -> ValidationResult:
        fp = (input_ or {}).get("file_path", "")
        if not fp:
            return ValidationResult.fail("file_path is required")
        if "content" not in (input_ or {}):
            return ValidationResult.fail("content is required")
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
        content = args["content"]
        file_path = os.path.expanduser(file_path)
        if not os.path.isabs(file_path):
            file_path = os.path.join(read_cwd(context), file_path)

        # 创建父目录
        parent = os.path.dirname(file_path)
        if parent and not os.path.isdir(parent):
            try:
                os.makedirs(parent, exist_ok=True)
            except Exception as e:  # noqa: BLE001
                return ToolResult(data=f"Error creating directories: {e}")

        existed = os.path.exists(file_path)
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(content)
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"Error writing file: {e}")

        # 记录到 readFileState(供 Edit 校验文件未被改动)
        _track_file_state(context, file_path, content)

        action = "Updated" if existed else "Created"
        msg = f"{action} file: {file_path}"
        budgeted, _meta = apply_result_budget(msg, self.max_result_size_chars, tool_name=self.name)
        return ToolResult(data=budgeted)


def _track_file_state(context: ToolUseContext, path: str, content: str) -> None:
    """记录文件状态到 readFileState(写后)。存 mtime_ns + 内容 hash,
    供下次 Edit/Write 校验(见 Problem.md S3/S4)。"""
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
