"""工具注册。对应原版 src/tools.ts 的 getAllBaseTools / getTools。

工具列表在每次 API 调用时重新组装(因为 isEnabled 可能随运行时状态变化)。
分三类:
1. 固定工具 -- 始终可用
2. 条件工具 -- 运行时检查
3. Feature-flag 工具 -- 默认关闭

deferred 工具(非 CORE_TOOLS)不发完整 schema 给 API,模型经 SearchExtraTools
发现后用 ExecuteExtraTool 调用(见 api/claude.py build_tool_schemas 的过滤)。
"""

from __future__ import annotations

import os
from typing import Any

from ccp.Tool import Tool, Tools, find_tool_by_name
from ccp.constants.tools import ALL_AGENT_DISALLOWED_TOOLS
from ccp.tools.ask_user_question import AskUserQuestionTool
from ccp.tools.bash import BashTool
from ccp.tools.cron import CronCreateTool, CronDeleteTool, CronListTool
from ccp.tools.edit import EditTool
from ccp.tools.execute_extra_tool import ExecuteExtraTool
from ccp.tools.glob import GlobTool
from ccp.tools.goal import GoalTool
from ccp.tools.grep import GrepTool
from ccp.tools.mcp_lsp import LSPTool, MCPTool
from ccp.tools.notebook_edit import NotebookEditTool
from ccp.tools.plan_mode import EnterPlanModeTool, ExitPlanModeTool
from ccp.tools.read import ReadTool
from ccp.tools.search_extra_tools import SearchExtraToolsTool
from ccp.tools.send_message import SendMessageTool
from ccp.tools.skill import SkillTool
from ccp.tools.sleep import SleepTool
from ccp.tools.task import TaskTool
from ccp.tools.task_tools import (
    TaskCreateTool,
    TaskGetTool,
    TaskListTool,
    TaskOutputTool,
    TaskStopTool,
    TaskUpdateTool,
)
from ccp.tools.todo_write import TodoWriteTool
from ccp.tools.web_fetch import WebFetchTool
from ccp.tools.web_search import WebSearchTool
from ccp.tools.workflow import WorkflowTool
from ccp.tools.worktree import EnterWorktreeTool, ExitWorktreeTool
from ccp.tools.write import WriteTool


def get_all_base_tools() -> list[Tool]:
    """对应原版 getAllBaseTools。返回全部工具实例列表(core + deferred)。"""
    return [
        # ── 核心文件操作 ──
        ReadTool(),
        WriteTool(),
        EditTool(),
        GlobTool(),
        GrepTool(),
        BashTool(),
        # ── 规划 / 任务 ──
        TodoWriteTool(),
        TaskTool(),  # Agent
        # ── Web ──
        WebFetchTool(),
        WebSearchTool(),
        # ── 交互 / 笔记 ──
        AskUserQuestionTool(),
        NotebookEditTool(),
        # ── Plan 模式 ──
        EnterPlanModeTool(),
        ExitPlanModeTool(),
        # ── Skills ──
        SkillTool(),
        # ── Cron ──
        CronCreateTool(),
        CronDeleteTool(),
        CronListTool(),
        # ── MCP ──
        MCPTool(),
        # ── 工具发现(deferred 机制)──
        SearchExtraToolsTool(),
        ExecuteExtraTool(),
        # ── deferred 工具(非 CORE_TOOLS,经 SearchExtraTools 发现)──
        SleepTool(),
        EnterWorktreeTool(),
        ExitWorktreeTool(),
        SendMessageTool(),
        # ── Task v2(结构化任务列表 + 后台任务)──
        TaskCreateTool(),
        TaskUpdateTool(),
        TaskListTool(),
        TaskGetTool(),
        TaskOutputTool(),
        TaskStopTool(),
        # ── LSP(默认关闭,ENABLE_LSP_TOOL=1 开启)──
        LSPTool(),
        # ── Workflow 编排(P5)──
        WorkflowTool(),
        # ── Goal 持续驱动(P5)──
        GoalTool(),
    ]


def get_tools(
    *,
    allowed_tools: list[str] | None = None,
    disallowed_tools: list[str] | None = None,
    is_subagent: bool = False,
    tool_permission_context: Any = None,
) -> Tools:
    """组装本次 API 调用的工具列表。对应原版 getTools。

    返回全部启用工具(含 deferred)。deferred 工具是否进 API schema
    由 api/claude.py build_tool_schemas 按 is_deferred_tool 过滤决定。
    - allowed_tools: 白名单(仅这些工具可用)
    - disallowed_tools: 黑名单
    - is_subagent: 子 agent 禁用递归工具(ALL_AGENT_DISALLOWED_TOOLS)
    - tool_permission_context: 权限上下文(对应原版 filterToolsByDenyRules)。
      整工具 deny(rule_content is None,如 "Bash" 而非 "Bash(rm *)")的工具
      从列表中剔除,使模型根本看不到该工具。
    """
    base = get_all_base_tools()
    out: list[Tool] = []
    for tool in base:
        if not tool.is_enabled():
            continue
        if is_subagent and tool.name in ALL_AGENT_DISALLOWED_TOOLS:
            continue
        if disallowed_tools and tool.name in disallowed_tools:
            continue
        if allowed_tools and tool.name not in allowed_tools:
            continue
        out.append(tool)
    # deny 预过滤:整工具 deny(content is None)的工具剔除(对应原版 filterToolsByDenyRules)
    if tool_permission_context is not None:
        deny_rules = getattr(tool_permission_context, "always_deny_rules", None) or {}
        if deny_rules:
            filtered: list[Tool] = []
            for tool in out:
                blanket_denied = False
                for src_rules in deny_rules.values():
                    contents = src_rules.get(tool.name)
                    if contents and any(c is None for c in contents):
                        blanket_denied = True
                        break
                if not blanket_denied:
                    filtered.append(tool)
            out = filtered
    return tuple(out)


__all__ = ["get_all_base_tools", "get_tools", "find_tool_by_name"]
