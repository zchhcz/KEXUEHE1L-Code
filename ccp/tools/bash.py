"""Bash 工具。对应原版 packages/builtin-tools/src/tools/BashTool/。

执行 shell 命令,结果上限 30000 字符(超出持久化到磁盘)。
支持 timeout 与 run_in_background。
"""

from __future__ import annotations

import asyncio
import os
import shlex
import sys

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import BASH_TOOL_NAME
from ccp.tools.common import MAX_RESULT_SIZE_BASH, apply_result_budget, read_cwd

DEFAULT_TIMEOUT_MS = 120_000  # 2 分钟(对应原版 getDefaultTimeoutMs)
MAX_TIMEOUT_MS = 600_000  # 10 分钟(对应原版 getMaxTimeoutMs)


# ── 只读命令判定辅助(S8)─────────────────────────────────────────
# 纯只读命令:任意 flag 均不写文件系统(find 的危险 flag 单独排除)。
_PURE_READ_ONLY_COMMANDS = {
    "cat", "ls", "pwd", "echo", "head", "tail", "wc", "which", "type",
    "true", "false", "test",
    "grep", "egrep", "fgrep", "rg", "ack", "ag", "fd", "find", "tree",
    "file", "stat", "du", "df",
    "env", "printenv", "whoami", "hostname", "uname", "date", "uptime", "id",
    "sort", "uniq", "cut", "tr", "paste", "column", "fold", "fmt",
    "diff", "comm", "cmp", "nl", "rev", "tac", "expand", "unexpand",
    "basename", "dirname", "realpath", "readlink", "seq",
    "md5sum", "sha1sum", "sha256sum", "shasum", "cksum",
    "objdump", "nm", "strings", "readelf",
}

# git 只读子命令(写操作如 commit/push/checkout/reset 等不算)
_GIT_READ_ONLY_SUBS = {
    "status", "diff", "log", "show", "blame", "shortlog", "ls-files",
    "ls-tree", "remote", "rev-parse", "describe", "branch", "config",
    "reflog", "name-rev", "grep", "stash list", "tag -l", "for-each-ref",
}

# find 的危险 flag(写/执行)
_FIND_DANGEROUS_FLAGS = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fls", "-fprint"}

# node/python/npm/pip/cargo 只读子命令(仅查询版本/列表,不执行代码/不装包)
_VERSION_ONLY = {"--version", "-V", "-v"}


def _split_compound_command(command: str) -> list[str]:
    """按 shell 控制符 &&/||/;/| 拆分 compound(引号内分隔符不计)。"""
    parts: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(command)
    quote: str | None = None
    while i < n:
        c = command[i]
        if quote:
            cur.append(c)
            if c == quote:
                quote = None
            i += 1
            continue
        if c in ('"', "'"):
            quote = c
            cur.append(c)
            i += 1
            continue
        if c == "&" and i + 1 < n and command[i + 1] == "&":
            parts.append("".join(cur)); cur = []; i += 2; continue
        if c == "|" and i + 1 < n and command[i + 1] == "|":
            parts.append("".join(cur)); cur = []; i += 2; continue
        if c in (";", "|"):
            parts.append("".join(cur)); cur = []; i += 1; continue
        cur.append(c)
        i += 1
    if cur:
        parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def _has_write_redirection(cmd: str) -> bool:
    """检测未引用的 >/>>(写文件重定向)。引号内(单/双)的 > 是字面量不计。
    >& (fd 复制,如 2>&1)不算文件写。"""
    i = 0
    n = len(cmd)
    quote: str | None = None
    while i < n:
        c = cmd[i]
        if quote:
            if c == quote:
                quote = None
            i += 1
            continue
        if c in ('"', "'"):
            quote = c
            i += 1
            continue
        if c == ">":
            if i + 1 < n and cmd[i + 1] == ">":
                return True  # >>
            if i + 1 < n and cmd[i + 1] == "&":
                i += 1
                continue  # >&  fd 复制,非文件写
            return True  # >
        i += 1
    return False


def _has_unquoted_expansion(cmd: str) -> bool:
    """检测未(单)引用的 $/`(变量/命令展开)。bash 中双引号内 $ 仍展开,故只
    单引号抑制。`git diff $EVIL` / `echo $(rm x)` -> 非只读。"""
    i = 0
    n = len(cmd)
    sq = False  # 单引号内
    while i < n:
        c = cmd[i]
        if sq:
            if c == "'":
                sq = False
            i += 1
            continue
        if c == "'":
            sq = True
            i += 1
            continue
        if c in ("$", "`"):
            return True
        i += 1
    return False


def _is_single_read_only(cmd: str) -> bool:
    """单条命令(已拆 compound)是否只读。"""
    cmd = cmd.strip()
    if not cmd:
        return True  # 空段(如尾随 ;)
    try:
        parts = shlex.split(cmd, posix=(os.name != "nt"))
    except Exception:
        parts = cmd.split()
    if not parts:
        return True
    first = os.path.basename(parts[0])
    args = parts[1:]
    # find 危险 flag
    if first == "find":
        if any(a in _FIND_DANGEROUS_FLAGS for a in args):
            return False
        return True
    if first in _PURE_READ_ONLY_COMMANDS:
        return True
    if first == "git":
        sub = args[0] if args else ""
        return sub in _GIT_READ_ONLY_SUBS
    if first in ("node", "python", "python3", "python2"):
        return bool(args) and args[0] in _VERSION_ONLY
    if first in ("npm", "pnpm", "yarn"):
        sub = args[0] if args else ""
        return sub in ("list", "ls", "view", "outdated", "info", "show") or sub in _VERSION_ONLY
    if first in ("pip", "pip3"):
        sub = args[0] if args else ""
        return sub in ("list", "show") or sub in _VERSION_ONLY
    if first == "cargo":
        sub = args[0] if args else ""
        return sub in ("tree", "audit", "metadata") or sub in _VERSION_ONLY
    return False


class BashInput(BaseModel):
    command: str = Field(..., description="The command to execute.")
    timeout: int | None = Field(None, description="Optional timeout in milliseconds (max 600000).")
    description: str | None = Field(
        None, description="Clear description of what this command does (5-10 words)."
    )
    run_in_background: bool | None = Field(
        False, description="Run the command in the background, detached."
    )
    # M11:对齐原版 BashInput.dangerouslyDisableSandbox。端口当前沙箱未实现,
    # 该字段仅占位(接受输入不报 schema 错),待沙箱接入后生效。
    dangerously_disable_sandbox: bool | None = Field(
        False,
        description="Set to true to disable sandboxing for this command. "
        "Has no effect unless sandbox mode is enabled.",
    )


_BASH_PROMPT_COMMON = """\
Executes a given Bash command. Use for shell operations: package installs, test runners, build commands, git operations.
- Working directory persists between calls, but shell state (env vars, functions) does not.
- Prefer dedicated tools over Bash equivalents (Read over cat, Edit over sed, Glob over find, Grep over grep).
- Avoid using find, grep, cat, head, tail, sed, awk, or echo via Bash unless a dedicated tool cannot accomplish your task.
- You can use `run_in_background` to run a command detached; you'll be notified when it completes.
- For long-running commands, set a sensible `timeout` (max 600000 ms).
- IMPORTANT: do not re-run a denied command verbatim; adjust your approach.
"""

if os.name == "nt":
    _BASH_PROMPT = _BASH_PROMPT_COMMON + (
        "- IMPORTANT: on this platform the shell is cmd.exe (Git Bash), NOT bash. "
        "Do NOT use bash-only syntax: `$(...)` command substitution, backticks, "
        "heredocs (`<<EOF`), `$VAR` expansion, or `&&`/`||` chains are bashisms. "
        "Use `%VAR%` for env vars, forward slashes in paths, `/dev/null` not `NUL`, "
        "and `$VAR` only inside Git Bash contexts. Prefer forward slashes and quote paths."
    )
else:
    _BASH_PROMPT = _BASH_PROMPT_COMMON + (
        "- The shell is /bin/bash. Use standard bash syntax: `$(...)` for command "
        "substitution, `$VAR` for env vars, `&&`/`||` for chaining, heredocs as needed."
    )


class BashTool(Tool):
    name = BASH_TOOL_NAME
    input_schema = BashInput
    max_result_size_chars = MAX_RESULT_SIZE_BASH

    async def description(self, input_: dict, options: dict) -> str:
        # M7 修复:优先用模型填写的 description 字段,而非忽略它去 shlex 取首 token
        desc = (input_ or {}).get("description")
        if desc:
            return desc
        cmd = (input_ or {}).get("command", "")
        if cmd:
            import shlex

            try:
                first = shlex.split(cmd, posix=(os.name != "nt"))[0] if cmd.strip() else ""
                if first:
                    return f"Bash command: {first}"
            except Exception:
                pass
        return "Bash command"

    async def prompt(self) -> str:
        return _BASH_PROMPT

    def is_concurrency_safe(self, input_: dict) -> bool:
        """只读命令可并发(S7 修复,对齐原版 BashTool.isConcurrencySafe)。"""
        return self.is_read_only(input_)

    def is_read_only(self, input_: dict) -> bool:
        """只读命令判定(影响 plan 模式 + 并发安全)。对应原版 checkReadOnlyConstraints。

        S8 修复:原 startswith 前缀匹配严重误判(`ls && rm -rf /` 被判只读、
        `cat f > /etc/passwd` 被判只读、`git diff $EVIL` 被判只读)。原版用
        tree-sitter AST + COMMAND_ALLOWLIST 约 2000 行;端口做保守简化(宁可误判
        为非只读多弹一次权限,也不把写命令放进 plan 模式):
        - 拆 compound(&&/||/;/|),所有子命令都必须只读;
        - 未引用重定向 >/>>(写文件)-> 非只读;
        - 未引用 $/`(变量/命令展开,可能任意内容)-> 非只读;
        - 每个子命令首 token 命中只读 allowlist 且无危险 flag(find -exec/-delete 等)-> 只读。
        """
        cmd = (input_ or {}).get("command", "").strip()
        if not cmd:
            return False
        if _has_write_redirection(cmd) or _has_unquoted_expansion(cmd):
            return False
        for sub in _split_compound_command(cmd):
            if not _is_single_read_only(sub):
                return False
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        cmd = (input_ or {}).get("command", "")
        if not cmd or not cmd.strip():
            return ValidationResult.fail("command is required")
        timeout = (input_ or {}).get("timeout")
        if timeout is not None and (timeout < 0 or timeout > MAX_TIMEOUT_MS):
            return ValidationResult.fail(
                f"timeout must be between 0 and {MAX_TIMEOUT_MS}", error_code=400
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
        command = args.get("command", "")
        timeout_ms = args.get("timeout") or DEFAULT_TIMEOUT_MS
        run_in_bg = args.get("run_in_background")

        # 选择 shell:Windows 用 cmd;posix 用 /bin/bash
        if os.name == "nt":
            shell_args = ["cmd.exe", "/c", command]
        else:
            shell_args = ["/bin/bash", "-c", command]

        cwd = read_cwd(context)

        try:
            if run_in_bg:
                # M11:后台运行 -- 注册到 BackgroundTask 注册表,返回 task_id,
                # 输出异步收集到 bt.output 供 TaskOutput 读取,TaskStop 可取消。
                # 对应原版 spawnShellTask -> AppState.tasks。
                task_id = await _spawn_background_shell(
                    shell_args, cwd=cwd, description=command, context=context
                )
                return ToolResult(
                    data=f"Background task started (task_id={task_id}). "
                    f"Use TaskOutput with task_id={task_id} to read output, "
                    f"or TaskStop with task_id={task_id} to terminate."
                )

            proc = await asyncio.create_subprocess_exec(
                *shell_args,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(), timeout=timeout_ms / 1000
                )
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                return ToolResult(data=f"Command timed out after {timeout_ms} ms: {command}")

            stdout = (stdout_b or b"").decode("utf-8", errors="replace")
            stderr = (stderr_b or b"").decode("utf-8", errors="replace")
            exit_code = proc.returncode

            output = stdout
            if stderr:
                output = f"{stdout}\n<stderr>\n{stderr}" if stdout else f"<stderr>\n{stderr}"

            # 进度回调(BashTool 流式输出命令行)
            if on_progress and stdout:
                on_progress(_progress(context, stdout))

            content, persisted = apply_result_budget(
                output, self.max_result_size_chars, tool_name=self.name
            )

            result_text = content if exit_code == 0 else f"{content}\n[exit code: {exit_code}]"
            if exit_code != 0 and not stderr and not stdout:
                result_text = f"Command failed with exit code {exit_code}."
            return ToolResult(data=result_text)
        except FileNotFoundError as e:
            return ToolResult(data=f"Failed to start command: {e}")
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"Error executing command: {e}")


def _progress(context, data):
    from ccp.Tool import ToolProgress

    return ToolProgress(tool_use_id=getattr(context, "tool_use_id", "") or "", data={"type": "bash_output", "output": data})


# M11:后台 shell 任务 -- 注册到 BackgroundTask 注册表,输出收集供 TaskOutput 读取
async def _spawn_background_shell(
    shell_args: list[str],
    *,
    cwd: str,
    description: str,
    context: ToolUseContext,
) -> str:
    """启动后台 shell,注册到 BackgroundTask 表,返回 task_id。

    对应原版 spawnShellTask:进程输出异步收集到 bt.output,完成时写 bt.result;
    TaskStop 通过 bt.cancel(此处为 proc 引用)终止进程。"""
    import uuid

    from ccp.services.tasks import (
        append_background_output,
        complete_background_task,
        register_background_task,
    )

    task_id = f"shell-{uuid.uuid4().hex[:8]}"
    proc = await asyncio.create_subprocess_exec(
        *shell_args,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    # cancel 句柄:stop_background_task 会调用 cancel()(此处包装 proc.kill)
    def _cancel():
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass

    register_background_task(task_id, "shell", description=description, cancel=_cancel)

    # 后台收集输出(不阻塞 call() 返回)
    async def _collect():
        try:
            stdout_b, stderr_b = await proc.communicate()
            stdout = (stdout_b or b"").decode("utf-8", errors="replace")
            stderr = (stderr_b or b"").decode("utf-8", errors="replace")
            if stdout:
                append_background_output(task_id, stdout)
            if stderr:
                append_background_output(task_id, f"<stderr>\n{stderr}")
            exit_code = proc.returncode
            status = "completed" if exit_code == 0 else "failed"
            result = f"[exit code: {exit_code}]" if exit_code != 0 else None
            complete_background_task(task_id, result=result, status=status)
        except asyncio.CancelledError:
            complete_background_task(task_id, status="cancelled")
            raise
        except Exception:  # noqa: BLE001
            complete_background_task(task_id, status="failed", result="collection error")

    asyncio.create_task(_collect())
    return task_id
