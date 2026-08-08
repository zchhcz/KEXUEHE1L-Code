"""Hooks 子系统。对应原版 src/utils/hooks.ts + src/services/tools/toolHooks.ts。

command + http hook:shell 子进程 / httpx POST;prompt + agent hook:模型调用
(单轮 prompt / 多轮带工具 agent,第二十四轮实装)。
覆盖 8 事件:PreToolUse / PostToolUse / Stop / UserPromptSubmit / SessionStart /
SessionEnd / PreCompact / PostCompact。
"""

from __future__ import annotations

from ccp.services.hooks.config import (
    get_hooks_config,
    get_matching_hooks,
    matches_pattern,
)
from ccp.services.hooks.integration import (
    execute_post_compact_hooks,
    execute_post_tool_hooks,
    execute_pre_compact_hooks,
    execute_pre_tool_hooks,
    execute_session_end_hooks,
    execute_session_start_hooks,
    execute_stop_hooks,
    execute_user_prompt_submit_hooks,
)
from ccp.services.hooks.runner import aggregate_results, execute_hooks
from ccp.services.hooks.types import (
    AggregatedHookResult,
    HookBlockingError,
    HookCommand,
    HookInput,
    HookMatcher,
    HOOK_EVENTS,
    IMPLEMENTED_HOOK_EVENTS,
)

__all__ = [
    "AggregatedHookResult",
    "HookBlockingError",
    "HookCommand",
    "HookInput",
    "HookMatcher",
    "HOOK_EVENTS",
    "IMPLEMENTED_HOOK_EVENTS",
    "get_hooks_config",
    "get_matching_hooks",
    "matches_pattern",
    "aggregate_results",
    "execute_hooks",
    "execute_pre_tool_hooks",
    "execute_post_tool_hooks",
    "execute_stop_hooks",
    "execute_user_prompt_submit_hooks",
    "execute_session_start_hooks",
    "execute_session_end_hooks",
    "execute_pre_compact_hooks",
    "execute_post_compact_hooks",
]
