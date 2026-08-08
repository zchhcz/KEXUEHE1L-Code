"""Read 工具。对应原版 packages/builtin-tools/src/tools/FileReadTool/。

读文件,cat -n 格式(行号从 1 起),默认最多 2000 行。
支持 offset/limit。永不持久化结果(避免 Read->file->Read 循环)。
"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import FILE_READ_TOOL_NAME
from ccp.tools.common import MAX_RESULT_SIZE_READ, apply_result_budget, read_cwd

MAX_LINES_TO_READ = 2000

# L2/L4:二进制文件扩展名(读这些扩展名直接拒/警告,不尝试 UTF-8 解码)
_BINARY_EXTS = {
    ".zip", ".gz", ".tar", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".obj", ".o", ".a",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff",
    ".pdf",  # PDF 需专用解析(原版按页提取),端口暂不支持,按二进制拒
    ".mp3", ".mp4", ".avi", ".mov", ".wav", ".flac", ".ogg",
    ".class", ".jar", ".war",
    ".pyc", ".pyo", ".pyd",
    ".db", ".sqlite", ".sqlite3",
}
# L2:device 文件路径(读 /dev/zero 等会 hang/OOM)。Windows 设备名另列。
_DEVICE_PATHS = {
    "/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom",
    "/dev/tty", "/dev/console", "/dev/stdin", "/dev/stdout", "/dev/stderr",
}
# L4:Windows 保留设备名(读 CON/PRN/NUL/COM1 等会 hang 或语义异常)
_WIN_DEVICE_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


class ReadInput(BaseModel):
    file_path: str = Field(..., description="The absolute path to the file to read.")
    offset: int | None = Field(None, description="The line number to start reading from (1-indexed).")
    limit: int | None = Field(None, description="The number of lines to read (max 2000).")


_READ_PROMPT = f"""\
Reads a file from the local filesystem. You can access any file directly by using this tool.
Assume this tool is able to read all files on the machine. If the User provides a path to a file assume that path is valid.

Usage:
- The file_path parameter must be an absolute path, not a relative path.
- By default, it reads up to {MAX_LINES_TO_READ} lines starting from the beginning of the file.
- You can optionally specify a line offset and limit, but it's recommended to read the whole file by not providing these parameters.
- Results are returned using cat -n format, with line numbers starting at 1.
- This tool allows reading images (eg PNG, JPG). Image contents are presented visually (multimodal).
- This tool can read Jupyter notebooks (.ipynb) and returns all cells with outputs.
- This tool can only read files, not directories. To read a directory, use an ls command via the Bash tool.
- If you read a file that exists but has empty contents you will receive a warning in place of file contents.
"""


class ReadTool(Tool):
    name = FILE_READ_TOOL_NAME
    input_schema = ReadInput
    max_result_size_chars = MAX_RESULT_SIZE_READ

    async def description(self, input_: dict, options: dict) -> str:
        return "Read a file from the local filesystem."

    async def prompt(self) -> str:
        return _READ_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        # Read 只读无副作用,可并行(S7 修复,对齐原版 FileReadTool.isConcurrencySafe)
        return True

    def is_search_or_read_command(self, input_: dict) -> dict:
        return {"isSearch": False, "isRead": True, "isList": False}

    def validate_input(self, input_: dict) -> ValidationResult:
        fp = (input_ or {}).get("file_path", "")
        if not fp:
            return ValidationResult.fail("file_path is required")
        offset = (input_ or {}).get("offset")
        if offset is not None and offset < 1:
            return ValidationResult.fail("offset must be >= 1")
        limit = (input_ or {}).get("limit")
        if limit is not None and limit > MAX_LINES_TO_READ:
            return ValidationResult.fail(f"limit must be <= {MAX_LINES_TO_READ}")
        # L4:fail-fast 预检(原版 validateInput 在此阶段就拒 directory/device/binary/UNC)。
        # 注意:此处不解析相对路径(无 context),仅对绝对路径与已存在路径做检查;
        # 相对路径的 directory/device 检查在 call() 内解析 cwd 后兜底。
        norm = os.path.normpath(fp)
        # UNC 路径(\\?\、\\server\share)直接拒(原版拒 UNC,端口对齐)
        if norm.startswith("\\\\") or norm.startswith("//"):
            return ValidationResult.fail(
                f"UNC paths are not supported: {fp}", error_code=400
            )
        # Windows 设备名(CON/PRN/NUL/COM1 等)
        stem = os.path.splitext(os.path.basename(norm))[0].upper()
        if stem in _WIN_DEVICE_NAMES:
            return ValidationResult.fail(
                f"Windows device file is not readable: {fp}", error_code=400
            )
        # POSIX device 文件(/dev/zero 等读会 hang/OOM)
        # 路径分隔符归一化(Windows 上 /dev/zero normpath 得 \dev\zero)
        posix_norm = norm.replace("\\", "/")
        if posix_norm in _DEVICE_PATHS:
            return ValidationResult.fail(
                f"Device file is not readable: {fp}", error_code=400
            )
        # 已存在的目录 -> 拒(call() 也会兜底,这里 fail-fast 省 I/O)
        if os.path.isdir(fp):
            return ValidationResult.fail(
                f"Path is a directory, not a file: {fp}. Use an ls command via Bash to list it.",
                error_code=400,
            )
        # 二进制扩展名 -> 拒(图片单独允许,其余二进制不读)
        ext = os.path.splitext(fp)[1].lower()
        if ext and ext in _BINARY_EXTS and ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
            return ValidationResult.fail(
                f"Binary file ({ext}) is not readable as text: {fp}.", error_code=400
            )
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
        offset = args.get("offset") or 1
        limit = args.get("limit") or MAX_LINES_TO_READ

        # 解析 ~ 与相对路径
        file_path = os.path.expanduser(file_path)
        if not os.path.isabs(file_path):
            file_path = os.path.join(read_cwd(context), file_path)

        # L2:device 文件阻断(相对路径解析后再次检查,防 /dev/zero 等 hang/OOM)
        norm = os.path.normpath(file_path)
        posix_norm = norm.replace("\\", "/")
        if posix_norm in _DEVICE_PATHS:
            return ToolResult(data=f"Error reading file: device file not readable: {file_path}")
        stem = os.path.splitext(os.path.basename(norm))[0].upper()
        if stem in _WIN_DEVICE_NAMES:
            return ToolResult(data=f"Error reading file: Windows device file not readable: {file_path}")

        if not os.path.exists(file_path):
            return ToolResult(data=f"File does not exist: {file_path}")
        if os.path.isdir(file_path):
            return ToolResult(
                data=f"Path is a directory, not a file: {file_path}. Use an ls command via Bash to list it."
            )

        # 图片处理:返回 base64 image block(在二进制嗅探之前,图片走专用路径)
        if _is_image(file_path):
            return ToolResult(data=_read_image(file_path))

        # L2:二进制内容嗅探(前 8KB 含 NUL 字节视为二进制,拒读避免乱码)
        # 扩展名已知的二进制(如 .pdf/.zip)在 validate_input 拦截;此处兜底
        # 无扩展名或扩展名不在清单中的二进制文件。
        if _looks_binary(file_path):
            return ToolResult(
                data=f"File appears to be binary (contains NUL bytes): {file_path}"
            )

        # L2:Jupyter notebook 走 JSON 解析,按 cell 格式化(原版返回 cells + outputs)
        if file_path.lower().endswith(".ipynb"):
            nb_result = _read_notebook(file_path)
            if nb_result is not None:
                return ToolResult(data=nb_result)

        try:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"Error reading file: {e}")

        # 记录文件状态(mtime + 全文 hash),供 Edit/Write 的防改动校验
        # (见 Problem.md S4:原 Read 不写 read_file_state 致 Edit 校验永远放行)
        _track_read_state(context, file_path, "".join(lines))

        total = len(lines)
        start = max(1, offset) - 1
        end = min(total, start + limit)
        selected = lines[start:end]

        # cat -n 格式
        width = len(str(end))
        out_lines = []
        for i, line in enumerate(selected, start=start + 1):
            rstrip = line.rstrip("\n")
            out_lines.append(f"{str(i).rjust(width)}\t{rstrip}")
        content = "\n".join(out_lines)

        if end < total:
            content += f"\n\n[{total - end} more lines not shown]"

        if not content.strip():
            content = "<system-reminder>File exists but has empty contents.</system-reminder>"

        # 结果预算:超 100K 字符持久化到磁盘,AI 只收 preview + 路径(对应原版
        # FileReadTool.maxResultSizeChars=100_000;见 Problem.md S1:原 1GB 致大文件全量灌入上下文)
        content, _ = apply_result_budget(content, self.max_result_size_chars, tool_name=self.name)
        return ToolResult(data=f"Contents of {file_path}:\n{content}")


def _is_image(path: str) -> bool:
    return path.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp"))


def _read_image(path: str) -> dict:
    import base64

    ext = os.path.splitext(path)[1].lower().lstrip(".")
    media = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
             "gif": "image/gif", "webp": "image/webp"}.get(ext, "image/png")
    with open(path, "rb") as f:
        data = base64.b64encode(f.read()).decode("ascii")
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": media, "data": data},
    }


def _looks_binary(path: str) -> bool:
    """L2:嗅探前 8KB 是否含 NUL 字节(二进制文件标志)。

    对应原版 FileReadTool 的二进制检测:UTF-8 文本不应含 NUL 字节。
    返回 True 表示是二进制,应拒读。"""
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
        return b"\x00" in chunk
    except OSError:
        return False


def _read_notebook(path: str) -> str | None:
    """L2:解析 Jupyter notebook(.ipynb),按 cell 格式化返回。

    对应原版 FileReadTool 读 .ipynb 时返回 cells(JSON)+ outputs。
    端口简化:遍历 cells,输出 cell 类型 + source + (code cell 的)outputs。
    解析失败(非合法 JSON)返回 None,交由调用方走文本读取兜底。"""
    import json

    try:
        with open(path, "r", encoding="utf-8") as f:
            nb = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(nb, dict) or "cells" not in nb:
        return None

    lines: list[str] = [f"Jupyter notebook: {path}"]
    cells = nb.get("cells") or []
    language = (nb.get("metadata", {}) or {}).get("language_info", {}).get("name", "python")
    lines.append(f"({len(cells)} cells, language: {language})")
    lines.append("")
    for i, cell in enumerate(cells):
        if not isinstance(cell, dict):
            continue
        ctype = cell.get("cell_type", "unknown")
        src = cell.get("source", "")
        if isinstance(src, list):
            src = "".join(src)
        lines.append(f"── cell {i} ({ctype}) ──")
        lines.append(str(src).rstrip("\n"))
        # code cell 输出
        if ctype == "code":
            outputs = cell.get("outputs") or []
            for out in outputs:
                if not isinstance(out, dict):
                    continue
                otype = out.get("output_type", "")
                if otype == "stream":
                    text = out.get("text", "")
                    if isinstance(text, list):
                        text = "".join(text)
                    lines.append(f"[stream:{out.get('name','')}] {str(text).rstrip()}")
                elif otype in ("execute_result", "display_data"):
                    data = out.get("data", {}) or {}
                    text = data.get("text/plain", "")
                    if isinstance(text, list):
                        text = "".join(text)
                    lines.append(f"[{otype}] {str(text).rstrip()}")
                elif otype == "error":
                    lines.append(f"[error] {out.get('ename','')}: {out.get('evalue','')}")
        lines.append("")
    return "\n".join(lines).rstrip() or None


def _track_read_state(context: ToolUseContext, path: str, raw_content: str) -> None:
    """Read 后记录文件状态(mtime_ns + 全文 hash),供 Edit/Write 防改动校验。

    对应原版 FileReadTool 末尾 readFileState.set(path, {content, timestamp, ...})。
    raw_content 为 readlines 拼接的全文(不受 offset/limit 影响),保证与 Edit 的
    全量读取哈希可比(见 Problem.md S4)。"""
    import hashlib

    cache = getattr(context, "read_file_state", None)
    if cache is None:
        return
    try:
        ts = os.stat(path).st_mtime_ns
    except OSError:
        ts = None
    digest = hashlib.sha256(raw_content.encode("utf-8")).hexdigest()
    try:
        cache[path] = {"content": raw_content, "hash": digest, "timestamp": ts}  # type: ignore[index]
    except Exception:
        pass
