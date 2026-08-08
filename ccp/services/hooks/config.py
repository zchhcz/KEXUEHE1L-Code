"""Hooks 配置加载与匹配。对应原版 src/utils/hooks.ts::getHooksConfig + getMatchingHooks +
matchesPattern。

配置从 settings.raw["hooks"][event] 取 [{matcher, hooks:[{type, command/url, ...}]}]。
匹配:按事件取 matchQuery(PreToolUse/PostToolUse -> tool_name;UserPromptSubmit -> 无;
SessionStart -> source;Stop -> reason;PreCompact/PostCompact -> trigger;SessionEnd -> reason),
过滤 matcher 命中(精确 / 管道 | 分隔 / 正则),if 条件过滤(permission rule 语法)。
"""

from __future__ import annotations

import re
from typing import Any

from ccp.services.hooks.types import HookCommand, HookInput, HookMatcher

# 单次运行 hook 记录(once=True 的 hook 执行后移除)
# P5-23 修复:原 _RUN_HOOKS: dict[str, set[int]] 且用 id(h)(Python 对象 id)作键,
# 但 runner.py 标记侧用字符串 once_key -> mark/check 键不匹配,once 永不生效;且 id(h)
# 跨配置重载/进程重启变化。统一用稳定字符串键(_once_key)。
_RUN_HOOKS: dict[str, set[str]] = {}  # session_id -> 已执行的 once hook 稳定键集合


def _once_key(hook: HookCommand) -> str:
    """once hook 的稳定标识。跨重载/重启不变,mark 与 check 共用(P5-23/H2)。"""
    return f"{hook.type}:{hook.command or hook.url or hook.prompt or ''}"


def get_hooks_config(hook_event: str, settings: Any = None) -> list[HookMatcher]:
    """从 settings 取某事件的 hook matchers。对应原版 getHooksConfig。"""
    if settings is None:
        try:
            from ccp.config.settings import get_initial_settings
            settings = get_initial_settings()
        except Exception:
            return []
    raw_hooks = getattr(settings, "hooks", None) or {}
    if not isinstance(raw_hooks, dict):
        return []
    event_matchers = raw_hooks.get(hook_event) or []
    return [_parse_matcher(m) for m in event_matchers if isinstance(m, dict)]


def _parse_matcher(raw: dict) -> HookMatcher:
    matcher = HookMatcher(matcher=raw.get("matcher"))
    for h in (raw.get("hooks") or []):
        if isinstance(h, dict):
            matcher.hooks.append(_parse_hook_command(h))
    return matcher


def _parse_hook_command(raw: dict) -> HookCommand:
    return HookCommand(
        type=raw.get("type", "command"),
        command=raw.get("command"),
        shell=raw.get("shell"),
        url=raw.get("url"),
        headers=raw.get("headers"),
        allowed_env_vars=raw.get("allowedEnvVars"),
        prompt=raw.get("prompt"),
        model=raw.get("model"),
        if_condition=raw.get("if"),
        timeout=raw.get("timeout"),
        status_message=raw.get("statusMessage"),
        once=bool(raw.get("once", False)),
        async_=bool(raw.get("async", False)),
        async_rewake=bool(raw.get("asyncRewake", False)),
    )


def matches_pattern(match_query: str, matcher: str) -> bool:
    """对应原版 matchesPattern。

    精确 / 管道 | 分隔 / 正则。
    """
    if not matcher or matcher == "*":
        return True
    # 简单字符串或管道分隔(无正则特殊字符除 |)
    if re.match(r"^[a-zA-Z0-9_|]+$", matcher):
        if "|" in matcher:
            patterns = [p.strip() for p in matcher.split("|")]
            return match_query in patterns
        return match_query == matcher
    # 正则
    try:
        return bool(re.search(matcher, match_query))
    except re.error:
        return False


def get_matching_hooks(hook_event: str, hook_input: HookInput,
                       settings: Any = None, tools: Any = None) -> list[tuple[HookCommand, str]]:
    """取匹配的 hooks。对应原版 getMatchingHooks。

    返回 [(HookCommand, hook_source), ...]。
    """
    matchers = get_hooks_config(hook_event, settings)
    if not matchers:
        return []
    match_query = _match_query_for_event(hook_event, hook_input)
    matched: list[tuple[HookCommand, str]] = []
    seen_keys: set[str] = set()
    for m in matchers:
        if match_query is not None and m.matcher and not matches_pattern(match_query, m.matcher):
            continue
        for h in m.hooks:
            # once 过滤(P5-23:用稳定字符串键,与 mark_run_once 一致)
            if h.once and _was_run_once(hook_input.session_id, _once_key(h)):
                continue
            # if 条件过滤(permission rule 语法,仅 PreToolUse/PostToolUse)
            if h.if_condition and not _evaluate_if(h.if_condition, hook_input, tools):
                continue
            # 去重(command/http 按 command/url)
            key = (h.type, h.command or h.url or "")
            if key in seen_keys:
                continue
            seen_keys.add(key)
            matched.append((h, "settings"))
    return matched


def _match_query_for_event(hook_event: str, hook_input: HookInput) -> str | None:
    """各事件对应的 matchQuery。对应原版 getMatchingHooks 的 switch。"""
    if hook_event in ("PreToolUse", "PostToolUse", "PostToolUseFailure",
                       "PermissionRequest", "PermissionDenied"):
        return hook_input.tool_name
    if hook_event == "SessionStart":
        return hook_input.source
    if hook_event in ("PreCompact", "PostCompact", "Setup"):
        return hook_input.trigger
    if hook_event == "SessionEnd":
        return hook_input.reason
    if hook_event == "Notification":
        return hook_input.notification_type
    if hook_event in ("SubagentStart", "SubagentStop"):
        return hook_input.agent_type
    return None  # UserPromptSubmit / Stop / TeammateIdle / TaskCreated / TaskCompleted 等无 matchQuery


def _evaluate_if(if_condition: str, hook_input: HookInput, tools: Any) -> bool:
    """评估 if 条件(permission rule 语法 "Bash(git *)"。

    复用 permissions.py 的命令/路径匹配。仅对 PreToolUse/PostToolUse 有意义。
    """
    if hook_input.hook_event_name not in ("PreToolUse", "PostToolUse", "PostToolUseFailure",
                                           "PermissionRequest"):
        return False
    # 解析 "ToolName(ruleContent)" 格式
    m = re.match(r"^([a-zA-Z0-9_]+)(\((.*)\))?$", if_condition.strip())
    if not m:
        return False
    cond_tool = m.group(1)
    cond_content = m.group(3)
    if hook_input.tool_name != cond_tool:
        return False
    if cond_content is None:
        return True  # 整工具匹配
    # 用 permissions 的命令/路径匹配
    from ccp.permissions.permissions import _match_command_pattern, _match_path
    from ccp.constants.tools import BASH_TOOL_NAME
    tool_input = hook_input.tool_input or {}
    if hook_input.tool_name == BASH_TOOL_NAME:
        return _match_command_pattern(tool_input.get("command", ""), cond_content)
    if "file_path" in tool_input:
        return _match_path(tool_input["file_path"], cond_content)
    return False


def _was_run_once(session_id: str, once_key: str) -> bool:
    return once_key in _RUN_HOOKS.get(session_id, set())


def mark_run_once(session_id: str, once_key: str) -> None:
    _RUN_HOOKS.setdefault(session_id, set()).add(once_key)


def reset_once_hooks(session_id: str | None = None) -> None:
    if session_id is None:
        _RUN_HOOKS.clear()
    else:
        _RUN_HOOKS.pop(session_id, None)
