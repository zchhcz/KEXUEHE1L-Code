"""Hooks 执行器。对应原版 src/utils/hooks.ts::executeHooks + execCommandHook +
execHttpHook + parseHookOutput + processHookJSONOutput。

并行执行匹配 hooks(各自超时),聚合结果。
command hook:子进程(shell),exit 2=blocking / 0=success / 非0非2=non_blocking_error。
http hook:httpx POST JSON。
prompt/agent hook:占位(需模型调用,P5)。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import weakref
from typing import Any

from ccp.services.hooks.config import _once_key, get_matching_hooks, mark_run_once
from ccp.services.hooks.types import (
    AggregatedHookResult,
    HookBlockingError,
    HookCommand,
    HookInput,
    IMPLEMENTED_HOOK_EVENTS,
    SESSION_END_HOOK_TIMEOUT_MS_DEFAULT,
    TOOL_HOOK_EXECUTION_TIMEOUT_MS,
)


async def execute_hooks(hook_input: HookInput, *, tool_use_id: str = "",
                        settings: Any = None, tools: Any = None,
                        signal: Any = None, messages: list = None,
                        context: Any = None) -> "list[AggregatedHookResult]":
    """执行某事件的全部匹配 hooks。对应原版 executeHooks(异步生成器,此处收集为列表)。

    返回聚合后的 AggregatedHookResult 列表(每个 hook 一个)。
    context:ToolUseContext(供 prompt/agent hook 取 client_config/agent_runner/模型)。
    """
    event = hook_input.hook_event_name
    if event not in IMPLEMENTED_HOOK_EVENTS:
        return []
    # KEXUEHE1L_SIMPLE 快速路径(对应原版)
    if os.environ.get("KEXUEHE1L_SIMPLE"):
        return []
    matched = get_matching_hooks(event, hook_input, settings, tools)
    if not matched:
        return []
    # 超时:SessionEnd 默认紧凑
    default_timeout = (SESSION_END_HOOK_TIMEOUT_MS_DEFAULT if event in ("SessionEnd",)
                       else TOOL_HOOK_EXECUTION_TIMEOUT_MS)
    # 并行执行
    async def _run_one(hook: HookCommand, source: str) -> AggregatedHookResult:
        t = (hook.timeout * 1000 if hook.timeout else default_timeout) / 1000
        try:
            try:
                if hook.type == "command":
                    return await asyncio.wait_for(_exec_command_hook(hook, hook_input), timeout=t)
                if hook.type == "http":
                    return await asyncio.wait_for(_exec_http_hook(hook, hook_input), timeout=t)
                if hook.type in ("prompt", "agent"):
                    # 递归防护:agent hook 子 agent 跑 query() 循环会再次触发 prompt/agent hook
                    # -> 无限递归。原版靠 abort 信号截断,端口用 _hook_agent_depth 计数器。
                    # depth>0 表示当前处于某 hook-agent 子查询内 -> 跳过(详见 model_hook.py)。
                    from ccp.services.hooks.model_hook import _hook_agent_depth
                    if _hook_agent_depth > 0:
                        return AggregatedHookResult(
                            outcome="non_blocking_error",
                            system_message=f"{hook.type} hook skipped (recursion guard)",
                        )
                    return await asyncio.wait_for(
                        _exec_model_hook(hook, hook_input, context=context,
                                         messages=messages, signal=signal),
                        timeout=t,
                    )
            except asyncio.TimeoutError:
                return AggregatedHookResult(outcome="non_blocking_error",
                                            system_message=f"hook {hook.type} timed out")
            except Exception as e:  # noqa: BLE001
                return AggregatedHookResult(outcome="non_blocking_error",
                                            system_message=f"hook execution error: {e}")
            return AggregatedHookResult(outcome="non_blocking_error",
                                        system_message=f"unknown hook type: {hook.type}")
        finally:
            if hook.once:
                # H2/P5-23 修复:原用 id(hook)(对象 id)作 once 键,跨重载变化且与
                # config.py 的 _was_run_once 检查键不匹配(int vs str)-> once 永不生效。
                # 统一用 config._once_key 稳定字符串键,mark 与 check 共用。
                mark_run_once(hook_input.session_id, _once_key(hook))

    results = await asyncio.gather(*[_run_one(h, s) for h, s in matched], return_exceptions=False)
    return list(results)


# ============================================================================
# prompt / agent hook(模型调用)分发
# ============================================================================
async def _exec_model_hook(hook: HookCommand, hook_input: HookInput, *,
                           context: Any = None, messages: list = None,
                           signal: Any = None) -> AggregatedHookResult:
    """分发 prompt / agent hook 到对应执行器。对应原版 hooks.ts 的 prompt/agent 分支。"""
    json_input = json.dumps(hook_input.to_dict())
    from ccp.services.hooks.model_hook import exec_agent_hook, exec_prompt_hook

    if hook.type == "prompt":
        return await exec_prompt_hook(hook, hook_input, json_input,
                                      context=context, messages=messages, signal=signal)
    # agent
    return await exec_agent_hook(hook, hook_input, json_input,
                                 context=context, messages=messages, signal=signal)


def aggregate_results(results: list[AggregatedHookResult]) -> AggregatedHookResult:
    """聚合多 hook 结果(deny>ask>allow;collect blocking/additional_contexts)。对应原版聚合。"""
    agg = AggregatedHookResult()
    behaviors = []
    for r in results:
        if r.prevent_continuation:
            agg.prevent_continuation = True
            if r.stop_reason:
                agg.stop_reason = r.stop_reason
        if r.blocking_error:
            agg.blocking_error = r.blocking_error
        if r.message:
            agg.message = r.message  # 后者覆盖(简化)
        if r.system_message:
            agg.system_message = r.system_message
        if r.additional_contexts:
            agg.additional_contexts.extend(r.additional_contexts)
        if r.updated_input:
            agg.updated_input = r.updated_input
        if r.updated_mcp_tool_output is not None:
            agg.updated_mcp_tool_output = r.updated_mcp_tool_output
        if r.permission_behavior:
            behaviors.append(r.permission_behavior)
    # deny > ask > allow 聚合
    if "deny" in behaviors:
        agg.permission_behavior = "deny"
    elif "ask" in behaviors:
        agg.permission_behavior = "ask"
    elif "allow" in behaviors:
        agg.permission_behavior = "allow"
    return agg


# ============================================================================
# command hook(子进程)
# ============================================================================
async def _exec_command_hook(hook: HookCommand, hook_input: HookInput) -> AggregatedHookResult:
    """执行 shell command hook。对应原版 execCommandHook。

    stdin 写 hook_input JSON;exit 2=blocking;0=success;非0非2=non_blocking_error。
    stdout 若 { 起始 -> JSON 解析 -> process_hook_json_output。
    """
    json_input = json.dumps(hook_input.to_dict())
    # shell 选择(对齐原版 execCommandHook shell resolution):
    # - powershell: pwsh -NoProfile -NonInteractive(跳过 bash POSIX 适配)
    # - Windows 非 PS: 优先 Git Bash(POSIX 适配)+ 无 bash 回退 cmd.exe
    # - posix: /bin/sh
    # 原版注释:"hooks run via Git Bash (Cygwin), NOT cmd.exe"--Windows bash hook 的
    # 路径须 POSIX 化(/c/Users/foo),.sh 脚本自动 prepend bash,SHELL_PREFIX POSIX 包装。
    use_powershell = hook.shell == "powershell"
    if use_powershell:
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", hook.command or ""]
        _hook_env = None  # 透传父进程 env
    elif sys.platform == "win32":
        # H1 修复:Windows 默认用 Git Bash(对齐原版),找不到 bash 回退 cmd.exe(fallback,
        # 不破坏无 Git Bash 环境)。powerShell hook 走上面分支不经此路径。
        from ccp.utils.windows_paths import find_git_bash, windows_path_to_posix_path

        bash_path = find_git_bash()
        hook_command = hook.command or ""
        if bash_path is not None:
            # .sh 脚本自动 prepend bash(原版 hooks.ts:945)
            stripped = hook_command.strip()
            if stripped and re.search(r"\.sh(\s|$|\")", stripped) and not stripped.startswith("bash "):
                hook_command = f"bash {hook_command}"
            # SHELL_PREFIX POSIX 包装(原版 hooks.ts:955)
            shell_prefix = os.environ.get("KEXUEHE1L_SHELL_PREFIX") or os.environ.get("CLAUDE_CODE_SHELL_PREFIX")
            if shell_prefix:
                # POSIX 引号包装:simple wrap(对齐原版 formatShellPrefixCommand 语义)
                hook_command = f"{shell_prefix} {hook_command}"
            # env 路径 POSIX 化(CLAUDE_PROJECT_DIR 等,原版 hooks.ts:967)
            # 注意:只转 CLAUDE_*/KEXUEHE1L_* 路径型 env,不转无关变量
            env_overrides: dict[str, str] = {}
            for k in ("CLAUDE_PROJECT_DIR", "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA"):
                v = os.environ.get(k)
                if v:
                    env_overrides[k] = windows_path_to_posix_path(v)
            cmd = [bash_path, "-c", hook_command]
            # env 透传 subprocess(原版用 ...subprocessEnv() + 覆盖)
            _hook_env = {**os.environ, **env_overrides}
        else:
            # fallback:无 Git Bash,维持 cmd.exe(原版无此回退--它要求装 Git Bash;
            # ccp 放宽:不装也能跑 cmd 语法 hook,只是 bash 语法 hook 会失败)
            cmd = ["cmd", "/c", hook_command]
            _hook_env = None
    else:
        cmd = ["/bin/sh", "-c", hook.command or ""]
        _hook_env = None

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_hook_env,
        )
    except FileNotFoundError as e:
        return AggregatedHookResult(outcome="non_blocking_error",
                                    system_message=f"hook shell not found: {e}")

    try:
        stdout_bytes, stderr_bytes = await proc.communicate(input=(json_input + "\n").encode("utf-8"))
    except Exception as e:  # noqa: BLE001
        return AggregatedHookResult(outcome="non_blocking_error",
                                    system_message=f"hook exec failed: {e}")
    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")
    status = proc.returncode if proc.returncode is not None else 1

    # exit 2 = blocking
    if status == 2:
        return AggregatedHookResult(
            blocking_error=HookBlockingError(
                blocking_error=stderr.strip() or stdout.strip() or "Blocked by hook",
                command=hook.command or "",
            ),
            outcome="blocking",
        )
    # 尝试 JSON 解析
    parsed = _parse_hook_output(stdout)
    if parsed.get("json") is not None:
        return _process_hook_json_output(parsed["json"], hook.command or "", hook_input.hook_event_name, stdout, stderr, status)
    # 非 0 非 2 = non_blocking_error
    if status != 0:
        return AggregatedHookResult(
            outcome="non_blocking_error",
            system_message=f"hook exited {status}: {stderr.strip() or stdout.strip()}",
        )
    # 成功:纯文本 stdout 作为 system_message
    return AggregatedHookResult(outcome="success", system_message=stdout.strip() or None)


# ============================================================================
# http hook
# ============================================================================
# H3 修复:httpx.AsyncClient 的连接池绑定创建它的事件循环,跨 loop 复用会报
# "attached to a different loop"。原版用 axios(隐式复用 Node 全局 agent 连接池);
# 这里按 running loop 分桶缓存:WeakKeyDictionary 以 loop 为弱键,loop 活着时复用
# 其 client(keep-alive 连接池),loop 被 GC 时自动清除条目。测试用 asyncio.run 每
# 测新建 loop,旧 loop GC 即清,既避免 id() 重用导致的跨测试误命中,也避免
# monkeypatch 撤销后缓存仍持 _FakeClient 污染下个测试(每测新 loop -> 新 client)。
_LOOP_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any]" = weakref.WeakKeyDictionary()


async def _get_http_client(timeout: float = 60.0) -> Any:
    """获取当前事件循环的共享 httpx.AsyncClient(惰性创建,绑定到当前 loop)。

    在协程内动态 import httpx,确保测试 monkeypatch httpx.AsyncClient 生效
    (惰性创建而非模块导入时创建,patch 始终命中最新 httpx.AsyncClient)。
    """
    import httpx
    loop = asyncio.get_running_loop()
    client = _LOOP_CLIENTS.get(loop)
    if client is None:
        client = httpx.AsyncClient(timeout=timeout)
        _LOOP_CLIENTS[loop] = client
    return client


async def close_all_http_clients() -> None:
    """关闭所有缓存的 http client(引擎关闭时调用,释放连接池)。

    对应原版进程退出时 axios/Node agent 连接池清理。
    """
    for client in list(_LOOP_CLIENTS.values()):
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001
            pass
    _LOOP_CLIENTS.clear()


async def _exec_http_hook(hook: HookCommand, hook_input: HookInput) -> AggregatedHookResult:
    """执行 http hook。对应原版 execHttpHook。"""
    if not hook.url:
        return AggregatedHookResult(outcome="non_blocking_error",
                                    system_message="http hook missing url")
    headers = {"Content-Type": "application/json", **(hook.headers or {})}
    # env var 插值
    headers = {k: _interpolate_env(v, hook.allowed_env_vars) for k, v in headers.items()}
    try:
        client = await _get_http_client(timeout=60.0)
        resp = await client.post(hook.url, json=hook_input.to_dict(), headers=headers)
    except Exception as e:  # noqa: BLE001
        return AggregatedHookResult(outcome="non_blocking_error",
                                    system_message=f"http hook failed: {e}")
    if resp.status_code >= 400:
        return AggregatedHookResult(outcome="non_blocking_error",
                                    system_message=f"http {resp.status_code}: {resp.text[:200]}")
    try:
        body = resp.json()
    except Exception:
        return AggregatedHookResult(outcome="non_blocking_error",
                                    system_message="http hook returned non-JSON")
    return _process_hook_json_output(body, hook.url, hook_input.hook_event_name, resp.text, "", resp.status_code)


def _interpolate_env(value: str, allowed: list[str] | None) -> str:
    """插值 $VAR / ${VAR}(仅 allowed 列表内的变量)。对应原版 allowedEnvVars。"""
    if not isinstance(value, str) or allowed is None:
        return value
    import re

    def repl(m: re.Match) -> str:
        var = m.group(1) or m.group(2)
        if var in allowed:
            return os.environ.get(var, "")
        return ""

    return re.sub(r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)", repl, value)


# ============================================================================
# hook 输出解析
# ============================================================================
def _parse_hook_output(stdout: str) -> dict:
    """解析 hook stdout。对应原版 parseHookOutput。"""
    trimmed = stdout.strip()
    if not trimmed.startswith("{"):
        return {"plain_text": stdout}
    try:
        return {"json": json.loads(trimmed)}
    except (json.JSONDecodeError, ValueError):
        return {"plain_text": stdout}


def _process_hook_json_output(json_out: dict, command: str, hook_event: str,
                              stdout: str, stderr: str, exit_code: int) -> AggregatedHookResult:
    """处理 hook JSON 输出。对应原版 processHookJSONOutput。

    解析 continue / decision(approve->allow, block->deny+blocking) / systemMessage /
    hookSpecificOutput(PreToolUse permissionDecision allow/deny/ask + updatedInput +
    additionalContext;UserPromptSubmit/PostToolUse/SessionStart additionalContext;
    PermissionDenied retry)。
    """
    result = AggregatedHookResult(outcome="success")
    # continue: false -> preventContinuation
    if json_out.get("continue") is False:
        result.prevent_continuation = True
        if json_out.get("stopReason"):
            result.stop_reason = json_out["stopReason"]
    # decision
    decision = json_out.get("decision")
    if decision == "approve":
        result.permission_behavior = "allow"
    elif decision == "block":
        result.permission_behavior = "deny"
        result.blocking_error = HookBlockingError(
            blocking_error=json_out.get("reason", "Blocked by hook"),
            command=command,
        )
    # systemMessage
    if json_out.get("systemMessage"):
        result.system_message = json_out["systemMessage"]
    # hookSpecificOutput
    hso = json_out.get("hookSpecificOutput") or {}
    hso_event = hso.get("hookEventName")
    if hso_event == "PreToolUse":
        perm = hso.get("permissionDecision")
        if perm == "allow":
            result.permission_behavior = "allow"
        elif perm == "deny":
            result.permission_behavior = "deny"
            result.blocking_error = HookBlockingError(
                blocking_error=hso.get("permissionDecisionReason") or json_out.get("reason", "Blocked by hook"),
                command=command,
            )
        elif perm == "ask":
            result.permission_behavior = "ask"
        if hso.get("updatedInput"):
            result.updated_input = hso["updatedInput"]
        if hso.get("additionalContext"):
            result.additional_contexts.append(hso["additionalContext"])
    elif hso_event in ("UserPromptSubmit", "PostToolUse", "SessionStart", "Setup",
                        "SubagentStart", "PostToolUseFailure", "Notification"):
        if hso.get("additionalContext"):
            result.additional_contexts.append(hso["additionalContext"])
    elif hso_event == "PermissionDenied":
        # retry 字段(简化:不重试,仅记录)
        pass
    # reason -> permission decision reason
    if result.permission_behavior and json_out.get("reason"):
        result.hook_permission_decision_reason = json_out["reason"]
    # 顶层 additionalContext(部分 hook 直接放顶层)
    if json_out.get("additionalContext") and not result.additional_contexts:
        result.additional_contexts.append(json_out["additionalContext"])
    return result
