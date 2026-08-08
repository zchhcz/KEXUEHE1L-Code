"""工具共享辅助。结果预算控制对应原版 applyToolResultBudget / maxResultSizeChars。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

# 各工具结果字符上限(对应原版各工具 maxResultSizeChars)
MAX_RESULT_SIZE_BASH = 30_000
MAX_RESULT_SIZE_READ = 100_000  # 对齐原版 FileReadTool.maxResultSizeChars(见 Problem.md S1)
MAX_RESULT_SIZE_GLOB = 10_000
MAX_RESULT_SIZE_GREP = 10_000
MAX_RESULT_SIZE_TODO = 10_000
MAX_RESULT_SIZE_TASK = 100_000

# M9 修复:持久化 tool result 的 preview 大小 + 结构化消息,对齐原版 toolResultStorage.ts。
# 原版 PREVIEW_SIZE_BYTES=2000(字节);buildLargeToolResultMessage 用 <persisted-output>
# 标签包裹(filepath/originalSize/isJson/preview/hasMore 结构化 schema)。
PREVIEW_SIZE_BYTES = 2000

# 对应原版 PERSISTED_OUTPUT_TAG / PERSISTED_OUTPUT_CLOSING_TAG(toolResultStorage.ts)
PERSISTED_OUTPUT_TAG = "<persisted-output>"
PERSISTED_OUTPUT_CLOSING_TAG = "</persisted-output>"


def truncate_output(output: str, max_chars: int) -> str:
    """截断超长输出,中间插入省略提示。对应原版工具结果截断(按字符 maxResultSizeChars)。"""
    if len(output) <= max_chars:
        return output
    keep = max_chars // 2
    head = output[:keep]
    tail = output[-keep:]
    omitted = len(output) - max_chars
    return (
        f"{head}\n\n... [{omitted} characters omitted] ...\n\n{tail}"
    )


def _format_file_size(size: int) -> str:
    """对应原版 formatFileSize(sizeInBytes)。<1KB 显字节;否则 KB/MB/GB 一位小数(去尾 .0)。"""
    kb = size / 1024
    if kb < 1:
        return f"{size} bytes"
    if kb < 1024:
        s = f"{kb:.1f}"
        return (s[:-2] if s.endswith(".0") else s) + "KB"
    mb = kb / 1024
    if mb < 1024:
        s = f"{mb:.1f}"
        return (s[:-2] if s.endswith(".0") else s) + "MB"
    gb = mb / 1024
    s = f"{gb:.1f}"
    return (s[:-2] if s.endswith(".0") else s) + "GB"


def _generate_preview(content: str, max_bytes: int) -> tuple[str, bool]:
    """生成 preview(对应原版 generatePreview)。

    M9 修复:head-only 按字节截断 + 换行边界对齐(避免截在行中)。返回 (preview, hasMore)。
    utf-8 安全:encode 取前 max_bytes,decode errors='ignore' 退到字符边界;若前 max_bytes
    内有换行且位于后半段(> max_bytes//2),截到该换行处(对齐原版 lastNewline > maxBytes*0.5)。
    """
    encoded = content.encode("utf-8")
    if len(encoded) <= max_bytes:
        return content, False
    head = encoded[:max_bytes].decode("utf-8", errors="ignore")
    last_newline = head.rfind("\n")
    if last_newline > max_bytes // 2:
        return head[:last_newline], True
    return head, True


def _build_large_tool_result_message(filepath: str, original_size: int,
                                     is_json: bool, preview: str, has_more: bool) -> str:
    """对应原版 buildLargeToolResultMessage:<persisted-output> 结构化消息。

    M9 修复:原复刻消息为纯文本 "[Output persisted to {path}] ...";原版用 <persisted-output>
    标签包裹 + filepath/originalSize/preview/hasMore 结构化 schema(模型见标签知完整输出已存盘)。
    """
    msg = f"{PERSISTED_OUTPUT_TAG}\n"
    msg += f"Output too large ({_format_file_size(original_size)}). Full output saved to: {filepath}\n\n"
    msg += f"Preview (first {_format_file_size(PREVIEW_SIZE_BYTES)}):\n"
    msg += preview
    msg += "\n...\n" if has_more else "\n"
    msg += PERSISTED_OUTPUT_CLOSING_TAG
    return msg


def apply_result_budget(content: str, max_chars: int, *, tool_name: str = "") -> tuple[str, dict | None]:
    """结果预算控制。超出 max_chars 则持久化到磁盘,返回 <persisted-output> 结构化消息 + 元信息。

    对应原版 applyToolResultBudget / maybePersistLargeToolResult:超限结果存盘,AI 只收到
    <persisted-output> 预览 + 文件路径。返回 (发给 AI 的 content, 持久化元信息|None)。

    M9 修复:消息改 <persisted-output> 结构化 schema(对齐 buildLargeToolResultMessage);
    persisted dict 改 {filepath, originalSize, isJson, preview, hasMore}(对齐 PersistedToolResult)。
    持久化路径用 temp 目录:原版用 session 目录(projectDir/sessionId/tool-results/{id}.{ext}),
    复刻 microcompact 清空 tool_result 不重存(idempotency 非必需),temp 绝对路径模型可 Read,
    session-scoped 清理为非阻塞简化(tool_name 保留入参对齐原版 analytics,当前未用)。
    """
    if len(content) <= max_chars:
        return content, None
    # 持久化到临时文件
    tmp_dir = _claude_tmp_dir()
    fd, path = tempfile.mkstemp(suffix=".txt", prefix="toolresult_", dir=tmp_dir, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        return truncate_output(content, max_chars), None

    # 复刻仅处理 str content(原版数组 content 才 isJson=true);str 恒 isJson=False
    is_json = False
    preview, has_more = _generate_preview(content, PREVIEW_SIZE_BYTES)
    msg = _build_large_tool_result_message(path, len(content), is_json, preview, has_more)
    persisted = {
        "filepath": path,
        "originalSize": len(content),
        "isJson": is_json,
        "preview": preview,
        "hasMore": has_more,
    }
    return msg, persisted


def _claude_tmp_dir() -> str:
    """对应原版 getClaudeTempDir。"""
    d = os.path.join(tempfile.gettempdir(), "kexuehe1l-code-python")
    os.makedirs(d, exist_ok=True)
    return d


def read_cwd(context) -> str:
    """从上下文取 cwd。"""
    cwd = getattr(context, "cwd", None)
    if cwd:
        return cwd
    return os.getcwd()
