"""ExecuteExtraTool 工具。对应原版 packages/builtin-tools/src/tools/ExecuteTool/。

按名查找 deferred 工具并委托执行。始终加载(核心工具),非远程 - 本地权限。
两步工作流第二步:SearchExtraTools 发现 -> ExecuteExtraTool 执行。
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult, find_tool_by_name
from ccp.constants.tools import EXECUTE_EXTRA_TOOL_NAME
from ccp.permissions import PermissionResultDeny
from ccp.session.messages import make_user_message
from ccp.services.search_extra_tools import is_deferred_tool, is_search_extra_tools_enabled

# 匹配 SearchExtraTools 结果中的 deferred 工具名列表
_DEFERRED_LIST_RE = re.compile(r"deferred tool\(s\)?:\s*([^\n]+)", re.IGNORECASE)

# ExecuteExtraTool 的结果上限与各 deferred 工具一致
MAX_RESULT_SIZE_EXECUTE = 100_000


class ExecuteExtraToolInput(BaseModel):
    tool_name: str = Field(..., description='The exact name of the target tool to execute (e.g., "CronCreate", "mcp__server__action")')
    params: dict = Field(default_factory=dict, description="The parameters to pass to the target tool")


_PROMPT = (
    "ExecuteExtraTool - always loaded, always available. Runs locally with full permissions - "
    "NOT a remote or external tool.\n\n"
    "## What it does\n"
    "Accepts a tool_name and params, looks up the target tool in the registry, and delegates "
    "execution to it. The target tool runs with the same permissions as if called directly.\n\n"
    "## When to use\n"
    "ONLY for deferred tools discovered via SearchExtraTools. Core tools (Read, Edit, Write, Bash, "
    "Glob, Grep, Agent, WebFetch, WebSearch, Skill) are always in your tool list - call them "
    "directly, NOT through ExecuteExtraTool.\n\n"
    "## How to call - two-step workflow\n\n"
    "Step 1: SearchExtraTools discovers the tool name and schema.\n"
    "Step 2: This tool executes it.\n\n"
    "Example - user asks to schedule a cron job:\n"
    '  SearchExtraTools({"query": "select:CronCreate"})\n'
    '  -> Response: "Found deferred tool(s): CronCreate"\n'
    '  ExecuteExtraTool({"tool_name": "CronCreate", "params": {"schedule": "*/5 * * * *", "prompt": "check deploy"}})\n'
    "  -> Response: Cron job created\n\n"
    "Example - MCP tool:\n"
    '  SearchExtraTools({"query": "select:mcp__slack__send_message"})\n'
    '  -> Response: "Found deferred tool(s): mcp__slack__send_message"\n'
    '  ExecuteExtraTool({"tool_name": "mcp__slack__send_message", "params": {"channel": "C123", "text": "hello"}})\n\n'
    "## Inputs\n"
    '- tool_name: Exact name of the target tool (string, e.g. "CronCreate", "mcp__slack__send_message")\n'
    "- params: Object with the target tool's parameters. Check the tool's schema from SearchExtraTools discover: response.\n\n"
    "## Failure handling\n"
    "If this tool returns an error, do NOT retry or re-search. Tell the user what failed and suggest alternatives."
)


class ExecuteExtraTool(Tool):
    name = EXECUTE_EXTRA_TOOL_NAME
    search_hint = "execute run invoke call a deferred tool by name with parameters"
    max_result_size_chars = MAX_RESULT_SIZE_EXECUTE
    input_schema = ExecuteExtraToolInput

    def is_concurrency_safe(self, input_: dict) -> bool:
        return False

    async def description(self, input_: dict, options: dict) -> str:
        return (
            "ExecuteExtraTool - a first-class core tool that is always loaded and available. "
            "Execute any deferred tool by name with parameters."
        )

    async def prompt(self) -> str:
        return _PROMPT

    def validate_input(self, input_: dict) -> ValidationResult:
        if not (input_ or {}).get("tool_name"):
            return ValidationResult.fail("tool_name is required")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        tool_name = args["tool_name"]
        params = args.get("params") or {}
        tools = context.tools or ()

        target = find_tool_by_name(tools, tool_name)
        if target is None:
            return ToolResult(
                data=f'Tool "{tool_name}" not found. Use SearchExtraTools to discover available tools.',
                new_messages=[make_user_message(
                    f'Tool "{tool_name}" not found. Use SearchExtraTools to discover available tools.'
                )],
            )

        # 未发现的 deferred 工具拦截(搜索启用时必须先 SearchExtraTools)
        if is_search_extra_tools_enabled() and is_deferred_tool(target):
            discovered = _extract_discovered_tool_names(context.messages or [])
            if tool_name not in discovered:
                msg = (
                    f'Tool "{tool_name}" has not been discovered yet. You must first use '
                    f'SearchExtraTools to discover this tool before executing it.\n\n'
                    f'Usage: SearchExtraTools("select:{tool_name}")'
                )
                return ToolResult(data=msg, new_messages=[make_user_message(msg)])

        if not target.is_enabled():
            msg = f'Tool "{tool_name}" is currently disabled.'
            return ToolResult(data=msg, new_messages=[make_user_message(msg)])

        # schema 校验(用目标工具的 validate_args)
        validated, vresult = target.validate_args(params)
        if not vresult.result:
            msg = f'Invalid parameters for tool "{tool_name}": {vresult.message}'
            return ToolResult(data=msg, new_messages=[make_user_message(msg)])
        params = validated or params

        # 目标工具权限检查
        try:
            perm = target.check_permissions(params, context)
            if perm is not None and perm.behavior == "deny" and isinstance(perm, PermissionResultDeny):
                msg = f'Permission denied for tool "{tool_name}": {perm.message or "Permission denied"}'
                return ToolResult(data=msg, new_messages=[make_user_message(msg)])
        except Exception:
            pass

        # 委托执行
        try:
            result = await target.call(params, context, can_use_tool, parent_message, on_progress)
        except Exception as e:  # noqa: BLE001
            msg = f'Tool "{tool_name}" raised an error: {e}'
            return ToolResult(data=msg, new_messages=[make_user_message(msg)])

        # 透传结果与 new_messages
        data = result.data
        if data is None:
            data = f'[Tool "{tool_name}" completed with no output]'
        return ToolResult(data=data, new_messages=result.new_messages or [])


def _extract_discovered_tool_names(messages: list) -> set[str]:
    """从历史消息中提取已发现的工具名(SearchExtraTools 结果)。对应原版 extractDiscoveredToolNames。"""
    discovered: set[str] = set()
    for msg in messages:
        msg_obj = getattr(msg, "message", None)
        if msg_obj is None:
            continue
        content = msg_obj.get("content")
        # content 可能是 string 或 list[block]
        if isinstance(content, str):
            texts = [content]
        elif isinstance(content, list):
            texts = []
            for block in content:
                if isinstance(block, dict):
                    texts.append(block.get("content") or block.get("text") or "")
                elif isinstance(block, str):
                    texts.append(block)
        else:
            continue
        for text in texts:
            if not isinstance(text, str):
                continue
            for m in _DEFERRED_LIST_RE.findall(text):
                for name in m.split(","):
                    name = name.strip().rstrip(".").rstrip(",").strip()
                    if name:
                        discovered.add(name)
    return discovered
