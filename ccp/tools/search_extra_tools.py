"""SearchExtraTools 工具。对应原版 packages/builtin-tools/src/tools/SearchExtraToolsTool/。

按关键词/TF-IDF 搜索 deferred 工具。两步工作流:
  Step1 SearchExtraTools("select:CronCreate") 发现工具名
  Step2 ExecuteExtraTool({"tool_name":"CronCreate","params":{...}}) 执行

查询形式:
- select:<name>  精确选择(支持逗号分隔多选)
- discover:<query>  返回 name+description+schema(不触发加载)
- 关键词  TF-IDF + 关键词混合排序
"""

from __future__ import annotations

import asyncio
import re

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult, find_tool_by_name
from ccp.constants.tools import SEARCH_EXTRA_TOOLS_TOOL_NAME
from ccp.services.search_extra_tools import (
    get_tool_index,
    is_deferred_tool,
    is_search_extra_tools_enabled,
    search_tools,
    search_tools_with_keywords,
)

KEYWORD_WEIGHT = 0.4
TFIDF_WEIGHT = 0.6


class SearchExtraToolsInput(BaseModel):
    query: str = Field(..., description='Query to find deferred tools. Use "select:<tool_name>" for direct selection, or keywords to search.')
    max_results: int = Field(5, description="Maximum number of results to return (default: 5)")


_PROMPT = (
    "Search for deferred tools by name or keyword. LOW PRIORITY - only use this tool when no core "
    "tool can accomplish the task. Core tools (Read, Edit, Write, Bash, Glob, Grep, Agent, WebFetch, "
    "WebSearch, Skill) are always available and should be used directly. This tool is for discovering "
    "additional capabilities like MCP tools, cron scheduling, worktree management, agent teams "
    "(TeamCreate, TeamDelete, SendMessage), etc.\n\n"
    "Deferred tools appear by name in <available-deferred-tools> messages.\n"
    " Returns matching tool names.\n\n"
    "## Two-step workflow (MUST follow exactly)\n\n"
    "Deferred tools CANNOT be called directly. You MUST use this two-step pattern:\n\n"
    'Step 1 - Search: Call this tool (SearchExtraTools) to discover the target tool.\n'
    '  Input: {"query": "select:CronCreate"}\n'
    '  Response: "Found 1 deferred tool(s): CronCreate. Use ExecuteExtraTool with {"tool_name": "<name>", "params": {...}} to invoke."\n\n'
    'Step 2 - Execute: Call ExecuteExtraTool to run the discovered tool.\n'
    '  Input: {"tool_name": "CronCreate", "params": {"schedule": "*/5 * * * *", "prompt": "check the deploy"}}\n'
    "  Response: the actual tool result.\n\n"
    "## Example: user asks \"schedule a cron to check deploy every 5 minutes\"\n\n"
    '1. SearchExtraTools({"query": "select:CronCreate"})\n'
    "   -> Response: Found deferred tool CronCreate\n"
    '2. ExecuteExtraTool({"tool_name": "CronCreate", "params": {"schedule": "*/5 * * * *", "prompt": "check the deploy"}})\n'
    "   -> Response: Cron job created successfully\n\n"
    "If you don't know the exact tool name, use keyword search first:\n"
    '1. SearchExtraTools({"query": "cron schedule"})\n'
    "   -> Response: Found deferred tool(s): CronCreate\n"
    '2. ExecuteExtraTool({"tool_name": "CronCreate", "params": {...}})\n\n'
    "## Query forms\n"
    '- "select:CronCreate" - exact tool name (fastest, preferred when you know the name from <available-deferred-tools>)\n'
    '- "select:CronCreate,CronList" - comma-separated multi-select\n'
    '- "discover:schedule cron job" - returns tool name + description + schema without loading. Use to understand a tool before calling it.\n'
    '- "notebook jupyter" - keyword search, up to max_results best matches\n'
    '- "+slack send" - require "slack" in the name, rank by remaining terms\n\n'
    "## Failure policy\n"
    "If ExecuteExtraTool fails, do NOT re-search for the same tool - it will loop. Stop and tell the user what failed."
)


class SearchExtraToolsTool(Tool):
    name = SEARCH_EXTRA_TOOLS_TOOL_NAME
    max_result_size_chars = 100_000
    input_schema = SearchExtraToolsInput

    def is_enabled(self) -> bool:
        return is_search_extra_tools_enabled()

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    async def description(self, input_: dict, options: dict) -> str:
        return "Search for deferred tools by name or keyword."

    async def prompt(self) -> str:
        return _PROMPT

    def validate_input(self, input_: dict) -> ValidationResult:
        if not (input_ or {}).get("query"):
            return ValidationResult.fail("query is required")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        query = args["query"]
        max_results = args.get("max_results") or 5
        tools = context.tools or ()
        deferred = [t for t in tools if is_deferred_tool(t)]

        # select: 前缀 - 精确选择
        m = re.match(r"^select:(.+)$", query, re.IGNORECASE)
        if m:
            requested = [s.strip() for s in m.group(1).split(",") if s.strip()]
            found: list[str] = []
            already_loaded: list[str] = []
            for name in requested:
                target = find_tool_by_name(deferred, name) or find_tool_by_name(tools, name)
                if target:
                    if target.name not in found:
                        found.append(target.name)
                        if find_tool_by_name(deferred, name) is None:
                            already_loaded.append(target.name)
                # missing 静默跳过(原版记日志)
            return ToolResult(data=_format_select(found, already_loaded, len(deferred)))

        # discover: 前缀 - 返回 name+desc+schema
        m = re.match(r"^discover:(.+)$", query, re.IGNORECASE)
        if m:
            discover_query = m.group(1).strip()
            index = await get_tool_index(tools)
            results = search_tools(discover_query, index, max_results)
            if not results:
                return ToolResult(data="No matching deferred tools found")
            lines = []
            for r in results:
                line = f"**{r.name}** (score: {r.score:.2f})\n{r.description}"
                lines.append(line)
            return ToolResult(data=f"Found {len(lines)} tools:\n" + "\n\n".join(lines))

        # 关键词 + TF-IDF 混合
        keyword_matches, index = await asyncio.gather(
            search_tools_with_keywords(query, deferred, tools, max_results),
            get_tool_index(tools),
        )
        tfidf_results = search_tools(query, index, max_results)

        merged: dict[str, float] = {}
        for rank, name in enumerate(keyword_matches):
            score = (len(keyword_matches) - rank) / len(keyword_matches) if keyword_matches else 0
            merged[name] = merged.get(name, 0.0) + score * KEYWORD_WEIGHT
        for r in tfidf_results:
            merged[r.name] = merged.get(r.name, 0.0) + r.score * TFIDF_WEIGHT

        deferred_names = {t.name for t in deferred}
        matches = [name for name, _ in sorted(merged.items(), key=lambda x: x[1], reverse=True)[:max_results]]
        already_loaded = [n for n in matches if n not in deferred_names]

        if not matches:
            return ToolResult(data=f"No matching deferred tools found (of {len(deferred)} deferred tools).")
        return ToolResult(data=_format_select(matches, already_loaded, len(deferred)))


def _format_select(found: list[str], already_loaded: list[str], total_deferred: int) -> str:
    """格式化搜索结果(对应原版 mapToolResultToToolResultBlockParam)。"""
    if not found:
        return "No matching deferred tools found."
    already_set = set(already_loaded)
    deferred_names = [n for n in found if n not in already_set]

    if not deferred_names and already_loaded:
        return (
            f"No deferred tools found. {', '.join(already_loaded)} "
            f"{'is' if len(already_loaded) == 1 else 'are'} already loaded as core tool(s) - "
            "call directly, do NOT search for or wrap in ExecuteExtraTool. "
            "SearchExtraTools is only for discovering tools NOT already in your tool list."
        )

    parts: list[str] = []
    if already_loaded:
        parts.append(
            f"Already loaded as core tool(s): {', '.join(already_loaded)}. "
            "Call these directly using your normal tool interface - do NOT use ExecuteExtraTool for them."
        )
    if deferred_names:
        parts.append(
            f"Found {len(deferred_names)} deferred tool(s): {', '.join(deferred_names)}.\n"
            'Use ExecuteExtraTool with {"tool_name": "<name>", "params": {...}} to invoke any of these deferred tools.'
        )
    return "\n".join(parts)
