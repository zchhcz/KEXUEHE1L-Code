"""autoMem 工具裁剪闸。对应原版 createAutoMemCanUseTool(extractMemories + autoDream 共用)。

Read/Grep/Glob 放行;Bash 仅只读;Edit/Write 仅 memory 目录内;其余拒绝。
"""

from __future__ import annotations

from ccp.permissions import PermissionResultAllow, PermissionResultDeny
from ccp.services.memdir.paths import is_auto_mem_path

_READ_ONLY_TOOLS = {"Read", "Grep", "Glob"}
_ALLOWED_WRITE_TOOLS = {"Edit", "Write", "NotebookEdit"}


def create_auto_mem_can_use_tool(memory_dir: str, cwd: str):
    """返回 can_use_tool 回调(auto_allow=True 模式下做裁剪)。

    签名与 make_can_use_tool_callback / orchestration._invoke_can_use_tool 一致:
    async (tool, args, context, perm) -> PermissionResult。
    (原为同步 3 参 (tool, input_, options) -> (bool, str),签名不匹配致 orchestration
    走 TypeError fallback 无脑 allow,裁剪闸完全失效--见 Problem.md P5-2,安全漏洞。)
    """

    async def can_use_tool(tool, args, context, perm):
        name = getattr(tool, "name", "")
        args = args or {}

        if name in _READ_ONLY_TOOLS:
            return PermissionResultAllow()
        if name == "Bash":
            # 仅只读命令
            try:
                if tool.is_read_only(args):
                    return PermissionResultAllow()
            except Exception:
                pass
            return PermissionResultDeny(
                message="Only read-only shell commands are permitted (ls/find/cat/stat/wc/head/tail/grep)."
            )
        if name in _ALLOWED_WRITE_TOOLS:
            file_path = args.get("file_path") or args.get("notebook_path") or ""
            if file_path and is_auto_mem_path(file_path, cwd):
                return PermissionResultAllow()
            return PermissionResultDeny(
                message=f"Edit/Write only allowed within the memory directory ({memory_dir})."
            )
        return PermissionResultDeny(
            message="Only Read, Grep, Glob, read-only Bash, and Edit/Write within the memory directory are allowed."
        )

    return can_use_tool
