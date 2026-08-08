"""编排层 QueryEngine。对应原版 src/QueryEngine.ts。

管理会话状态、构建查询参数、驱动 query()、持久化 transcript、提供子 agent runner。
处于交互层(REPL)与核心循环(query)之间。
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from typing import Any

from ccp.Tool import ToolUseContext
from ccp.api.client import AnthropicClientConfig, get_anthropic_client
from ccp.constants.prompts import get_system_prompt
from ccp.cost.tracker import CostTracker
from ccp.permissions import ToolPermissionContext
from ccp.permissions.permissions import make_can_use_tool_callback
from ccp.query import QueryParams, query
from ccp.session.messages import Message, Usage, make_user_message
from ccp.session.storage import SessionStorage
from ccp.tools import get_tools
from ccp.utils.ids import SessionId, create_session_id
from ccp.utils.model import get_main_loop_model, parse_user_specified_model

logger = logging.getLogger(__name__)


@dataclass
class EngineOptions:
    model: str | None = None
    cwd: str | None = None
    permission_mode: str = "default"
    max_turns: int = 50
    max_budget_usd: float | None = None
    allowed_tools: list[str] | None = None
    disallowed_tools: list[str] | None = None
    additional_dirs: list[str] = field(default_factory=list)
    custom_system_prompt: str | None = None
    append_system_prompt: str | None = None
    is_non_interactive: bool = False
    # 权限确认回调(交互式)
    can_use_tool: Any = None
    thinking_config: Any = None
    session_id: str | None = None
    client_config: AnthropicClientConfig | None = None
    # 子 agent 标识(extractMemories/autoCompact 等仅主循环触发)
    is_subagent: bool = False


def _extract_memories_done_cb(task: asyncio.Task) -> None:
    """extractMemories 后台任务完成回调(P5-20):检索并记录异常,避免
    "Task exception was never retrieved" 警告。"""
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception:
        # 静默记录;extractMemories 失败不应影响主会话
        pass


def _auto_dream_done_cb(task: asyncio.Task) -> None:
    """autoDream 后台任务完成回调:检索并记录异常,避免
    "Task exception was never retrieved" 警告(对齐 _extract_memories_done_cb)。"""
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception:
        # 静默记录;autoDream 失败不应影响主会话
        pass


class _SubagentReport(str):
    """str 子类携带子 agent token usage(P5-14 修复)。

    spawn_subagent 原返回纯 str(report),workflow _make_run_agent 无法取子 agent
    token 统计 -> AgentRunResult.usage 恒空 -> engine agent() 取 output_tokens 恒 0
    -> budget 永不计费。用 str 子类携带 .usage,所有调用方(Task 工具/extract_memories/
    workflow)当 str 用不受影响(非破坏性),_make_run_agent 经 getattr(report,'usage',None)
    取统计填 AgentRunResult。
    """

    def __new__(cls, value: str, usage: dict | None = None):
        inst = super().__new__(cls, value)
        inst.usage = usage or {}
        return inst


class QueryEngine:
    """对应原版 QueryEngine。管理一次会话的多轮交互。"""

    def __init__(self, options: EngineOptions | None = None):
        self.options = options or EngineOptions()
        self.model = self.options.model or get_main_loop_model()
        self.cwd = self.options.cwd or os.getcwd()
        self.session_id = self.options.session_id or create_session_id()
        self.messages: list[Message] = []
        self.cost_tracker = CostTracker()
        self.storage = SessionStorage(self.cwd, self.session_id)
        self.client_config = self.options.client_config or get_anthropic_client()
        self._abort = asyncio.Event()
        # MCP 客户端管理器(惰性连接)
        self.mcp_manager: Any = None
        self._mcp_connected = False
        self.fallback_model = self._resolve_fallback_model()
        # denial tracking(跨轮持久,同一对象引用)
        from ccp.utils.permissions.denial_tracking import create_denial_tracking_state
        self.denial_tracking = create_denial_tracking_state()
        # auto-compact tracking(跨轮持久)
        from ccp.services.compact.auto_compact import AutoCompactTrackingState
        self.auto_compact_tracking = AutoCompactTrackingState()
        # 文件状态缓存(跨轮持久:Read 写入,Edit/Write 校验防外部改动;见 Problem.md S3/S4)
        self.read_file_state: dict = {}
        # goal 持续驱动状态(P5)
        self._goal_budget_fired = False
        self._goal_last_output_tokens = 0
        # 加载已有会话(若有)
        if self.options.session_id:
            loaded = self.storage.load()
            if loaded:
                self.messages = loaded

    def interrupt(self) -> None:
        """用户中断(ESC)。"""
        self._abort.set()

    async def shutdown(self, reason: str = "exit") -> None:
        """会话结束:执行 SessionEnd hooks + 断开 MCP。对应原版 session end 流程。"""
        try:
            from ccp.services.hooks import execute_session_end_hooks
            ctx = self._make_hook_ctx()
            await execute_session_end_hooks(ctx, reason=reason)
        except Exception:
            logger.warning("SessionEnd hooks failed", exc_info=True)
        if self.mcp_manager is not None:
            try:
                await self.mcp_manager.disconnect_all()
            except Exception:
                logger.warning("MCP disconnect_all failed", exc_info=True)
        # H3 修复:关闭 http hook 缓存的 httpx.AsyncClient 连接池(对齐原版进程退出清理)
        try:
            from ccp.services.hooks.runner import close_all_http_clients
            await close_all_http_clients()
        except Exception:
            logger.warning("close_all_http_clients failed", exc_info=True)
        # 关闭 analytics 后端(对应原版 registerCleanup shutdownLangfuse + closeSentry)
        try:
            from ccp.services.analytics import close_sentry, shutdown_langfuse

            shutdown_langfuse()
            close_sentry()
        except Exception:
            logger.warning("analytics shutdown failed", exc_info=True)

    def _resolve_fallback_model(self) -> str | None:
        """解析降级模型。对应原版 fallbackModel 来源。优先级:settings.fallbackModel > env > 注册表降级链。"""
        # settings.fallbackModel
        from ccp.config.settings import get_initial_settings
        try:
            settings = get_initial_settings(self.cwd)
            fb = settings.raw.get("fallbackModel") if settings else None
            if fb:
                return parse_user_specified_model(fb)
        except Exception:
            pass
        env_fb = os.environ.get("KEXUEHE1L_FALLBACK_MODEL")
        if env_fb:
            return parse_user_specified_model(env_fb)
        # 注册表降级链:opus->sonnet->haiku
        from ccp.utils.model import is_opus, is_haiku, SONNET_46, HAIKU_45
        if is_opus(self.model):
            return SONNET_46
        if self.model == SONNET_46:
            return HAIKU_45
        return None

    async def _connect_mcp(self) -> None:
        """加载 MCP 配置并并发连接 server。对应原版 getMcpToolsCommandsAndResources(简化)。"""
        if self._mcp_connected:
            return
        self._mcp_connected = True
        try:
            from ccp.services.mcp import MCPClientManager, load_mcp_configs
            self.mcp_manager = MCPClientManager()
            configs = load_mcp_configs(self.cwd)
            if not configs:
                return
            # 并发连接(stdio batch=3,remote batch=20;此处统一 gather)
            async def _connect_one(name: str, cfg):
                try:
                    await self.mcp_manager.connect(name, cfg.to_transport_config())
                except Exception:
                    pass  # 单 server 失败不阻塞整体
            await asyncio.gather(*[_connect_one(n, c) for n, c in configs.items()])
        except Exception:
            self.mcp_manager = None

    def _mcp_tools(self) -> list:
        """已连接 MCP server 的工具(缓存)。"""
        if self.mcp_manager is None:
            return []
        try:
            return self.mcp_manager.get_all_tools()
        except Exception:
            return []

    def _mcp_clients(self) -> list:
        """已连接 MCPClient 列表(供 MCPTool.call 路由)。"""
        if self.mcp_manager is None:
            return []
        try:
            return self.mcp_manager.connected_clients()
        except Exception:
            return []

    def _build_tools(self, pctx=None):
        tools = get_tools(
            allowed_tools=self.options.allowed_tools,
            disallowed_tools=self.options.disallowed_tools,
            tool_permission_context=pctx,
        )
        # 追加已连接 MCP server 的工具
        tools = list(tools) + self._mcp_tools()
        return tools

    def _build_permission_context(self):
        """构造权限上下文。对应原版 getToolPermissionContext。

        RC-3/M5 根因修复:原 ToolUseContext.tool_permission_context 恒为空默认值
        (mode="default"、三类规则皆空),致 settings.json 的 allow/deny/ask 规则
        与 --permission-mode(plan/bypassPermissions/acceptEdits/dontAsk)全部失效
        -- 规则引擎读到的 pctx 永远是空的,deny/ask/allow 规则一条都匹配不上,
        模式兜底也恒走 "default" 分支。这里从 settings 解析规则、用
        options.permission_mode(经 settings.defaultMode 兜底)装配 pctx,
        注入 QueryParams + get_tools,使权限系统真正生效。
        """
        from ccp.config.settings import get_initial_settings
        from ccp.permissions.permissions import build_tool_permission_context

        try:
            settings = get_initial_settings(self.cwd)
        except Exception:
            logger.warning("load settings for permission context failed", exc_info=True)
            settings = None
        mode = self.options.permission_mode or "default"
        # options.permission_mode == "default" 视为未显式覆盖 -> 采用 settings.defaultMode
        # (cli.py 在无 --permission-mode 时传 "default",settings.json 的 defaultMode
        #  由此生效;若用户显式 --permission-mode plan 则 mode != "default" 不被覆盖)
        if mode == "default" and settings is not None:
            sm = getattr(settings, "permission_mode", None)
            if sm and sm != "default":
                mode = sm
        # should_avoid_permission_prompts 保持 False:print 模式靠 can_use_tool 的
        # auto_allow 把 Ask 转 Allow,若此处置 True 会在 check_tool_permission 直接 Deny
        # (orchestration 在 perm=Deny 时短路,can_use_tool 永不执行)致 print 模式崩溃。
        return build_tool_permission_context(
            settings, permission_mode=mode, should_avoid_permission_prompts=False
        )

    async def _build_system_prompt(self, tools) -> list[str]:
        """对应原版 fetchSystemPromptParts + getSystemPrompt。"""
        memory_prompt = await self._load_memory_prompt()
        auto_memory_prompt = self._load_auto_memory_prompt()
        if self.options.custom_system_prompt:
            return [self.options.custom_system_prompt]
        return await get_system_prompt(
            tools,
            self.model,
            self.cwd,
            self.options.additional_dirs,
            mcp_clients=self._mcp_clients(),
            memory_prompt=memory_prompt,
            auto_memory_prompt=auto_memory_prompt,
            append_system_prompt=self.options.append_system_prompt,
        )

    async def _load_memory_prompt(self) -> str | None:
        """加载 CLAUDE.md 记忆。对应原版 loadMemoryPrompt。"""
        from ccp.config.claudemd import load_claude_md

        return load_claude_md(self.cwd)

    def _load_auto_memory_prompt(self) -> str | None:
        """加载 memdir auto-memory 区。对应原版 loadMemoryPrompt(auto 路径)。"""
        try:
            from ccp.services.memdir import load_memory_prompt

            return load_memory_prompt(self.cwd)
        except Exception:
            return None

    def _fire_extract_memories(self) -> None:
        """查询循环结束 fire-and-forget 触发 extractMemories。对应原版 handleStopHooks。"""
        try:
            from ccp.services.extract_memories import execute_extract_memories, should_extract

            # P5-13 修复:原硬编码 is_subagent=False 且不传 is_non_interactive,
            # 致子 agent 也触发提取、且 is_non_interactive 分支永不生效
            if not should_extract(
                is_subagent=self.options.is_subagent,
                is_non_interactive=getattr(self.options, "is_non_interactive", False),
            ):
                return
            ctx = ToolUseContext(
                cwd=self.cwd,
                agent_runner=self.spawn_subagent,
                session_id=self.session_id,
                # P5-3 修复:原 ctx.messages 为空,spawn_subagent 收 parent_context
                # 却不读其 messages,extractMemories forked agent 看不到对话历史 ->
                # 提示词写 "Analyze the most recent ~N messages above" 但无 messages
                # above,agent 空转或幻觉编造记忆。这里把父对话历史灌入 ctx。
                messages=self.messages,
            )
            # P5-20 修复:原 create_task 无引用,异常永不检索 -> "Task exception was
            # never retrieved" 警告;P5-10:无去重致 N 轮并发跑同 memory 文件竞争
            task = asyncio.create_task(execute_extract_memories(ctx))
            task.add_done_callback(_extract_memories_done_cb)
        except Exception:
            pass

    def _fire_auto_dream(self) -> None:
        """查询循环结束 fire-and-forget 触发 autoDream 记忆整合。
        对应原版 stopHooks -> executeAutoDream。门控在 run_auto_dream 内部
        (enabled/autoMemory/time/scan-throttle/session/lock),此处仅做最便宜的
        enabled 短路,避免每轮无谓 create_task。"""
        try:
            from ccp.services.auto_dream import is_auto_dream_enabled, run_auto_dream

            if not is_auto_dream_enabled():
                return
            ctx = ToolUseContext(
                cwd=self.cwd,
                agent_runner=self.spawn_subagent,
                session_id=self.session_id,
            )
            task = asyncio.create_task(run_auto_dream(ctx))
            task.add_done_callback(_auto_dream_done_cb)
        except Exception:
            pass

    def _build_can_use_tool(self):
        if self.options.can_use_tool is not None:
            return self.options.can_use_tool
        # 非交互 -> auto_allow(print 模式);交互 -> 由 REPL 注入回调
        return make_can_use_tool_callback(auto_allow=self.options.is_non_interactive)

    async def run(self, user_input: str, *, on_event=None) -> list[dict]:
        """跑一轮用户输入。返回产生的事件列表。"""
        self._abort.clear()
        # 加入 user 消息(含 system-reminder 注入)
        user_msg = await self._make_user_message(user_input)
        self.messages.append(user_msg)

        # 惰性连接 MCP(首次 run 时)
        await self._connect_mcp()

        # SessionStart hooks(首次 run 时执行一次)
        if not getattr(self, "_session_started", False):
            self._session_started = True
            try:
                from ccp.services.hooks import execute_session_start_hooks
                ctx = self._make_hook_ctx()
                await execute_session_start_hooks(ctx, source="startup")
            except Exception:
                pass

        # RC-3/M5:装配权限上下文(规则 + 模式),先于 tools/system_prompt --
        # deny 预过滤后的工具列表才用于构建系统提示(避免提示描述模型用不了的工具)
        # 与 ToolUseContext(规则匹配/模式兜底)。原 pctx 恒空致权限系统全失效。
        pctx = self._build_permission_context()
        tools = self._build_tools(pctx)
        system_prompt = await self._build_system_prompt(tools)
        can_use_tool = self._build_can_use_tool()

        params = QueryParams(
            messages=self.messages,
            system_prompt=system_prompt,
            tools=tools,
            model=self.model,
            client_config=self.client_config,
            thinking_config=self.options.thinking_config,
            can_use_tool=can_use_tool,
            max_turns=self.options.max_turns,
            max_budget_usd=self.options.max_budget_usd,
            abort_signal=self._abort,
            cost_tracker=self.cost_tracker,
            on_event=on_event,
            mcp_clients=self._mcp_clients(),
            fallback_model=self.fallback_model,
            tool_permission_context=pctx,
            denial_tracking=self.denial_tracking,
            auto_compact_tracking=self.auto_compact_tracking,
            read_file_state=self.read_file_state,
            cwd=self.cwd,
            transcript_path=str(self.storage.path) if hasattr(self.storage, "path") else None,
            query_source="repl_main_thread" if not self.options.is_non_interactive else "sdk",
            agent_runner=self.spawn_subagent,
            session_id=self.session_id,
        )

        events: list[dict] = []
        async for event in query(params):
            events.append(event)
            if on_event is not None:
                on_event(event)

        # goal 预算记账(本轮新增 output token)
        self._charge_goal_tokens()

        # 持久化 transcript
        self.storage.save(self.messages)

        # extractMemories + autoDream:主循环结束时 fire-and-forget(仅主线程)
        if not self.options.is_subagent:
            self._fire_extract_memories()
            self._fire_auto_dream()

        return events

    async def _make_user_message(self, user_input: str) -> Message:
        """构造 user 消息,注入 system-reminder(git 状态/日期/CLAUDE.md)。对应原版 context 注入。"""
        from ccp.context import build_user_context_reminder

        reminder = build_user_context_reminder(self.cwd)
        content = user_input
        if reminder:
            content = f"{user_input}\n\n{reminder}"
        # UserPromptSubmit hooks:additionalContext 拼进 prompt
        try:
            from ccp.services.hooks import execute_user_prompt_submit_hooks
            ctx = self._make_hook_ctx()
            result = await execute_user_prompt_submit_hooks(user_input, ctx)
            if result.additional_contexts:
                content = content + "\n\n" + "\n".join(result.additional_contexts)
        except Exception:
            pass
        return make_user_message(content)

    def _make_hook_ctx(self):
        """构造 hooks 用的简易上下文(带 cwd/session_id/perm_mode/tools)。

        第二十四轮:补 client_config/agent_runner/main_loop_model,使 prompt/agent hook
        也能在此路径(UserPromptSubmit/SessionStart)调模型(PreToolUse/PostToolUse/Stop
        路径用 query.py 的完整 _build_tool_use_context,本就带这些字段)。
        """
        from ccp.Tool import ToolUseContext
        ctx = ToolUseContext(cwd=self.cwd, session_id=self.session_id)
        ctx.tools = tuple(self._build_tools())
        ctx.client_config = self.client_config
        ctx.agent_runner = self.spawn_subagent
        ctx.main_loop_model = self.model
        ctx.transcript_path = str(self.storage.path) if hasattr(self.storage, "path") else None
        return ctx

    # ── 子 agent runner(供 Task 工具)──────────────────────────
    async def spawn_subagent(
        self,
        prompt: str,
        *,
        subagent_type: str | None = None,
        model: str | None = None,
        run_in_background: bool = False,
        parent_context: ToolUseContext | None = None,
        on_progress=None,
        allowed_tools: list[str] | None = None,
        disallowed_tools: list[str] | None = None,
        can_use_tool: Any = None,
        max_turns: int = 30,
        system_prompt: str | None = None,
        append_system_prompt: str | None = None,
        cwd: str | None = None,
    ) -> str:
        """派生子 agent。对应原版 createSubagentContext + query + runForkedAgent。

        allowed_tools/can_use_tool/max_turns 供 extractMemories/autoDream 等
        forked agent 做工具裁剪(对应原版 createAutoMemCanUseTool)。
        cwd 覆盖父 cwd(workflow isolation:'worktree' 用,子 agent 跑在隔离 worktree)。
        """
        # 子 agent 用独立 QueryEngine,共享 client_config
        sub_opts = EngineOptions(
            model=model or self.model,
            cwd=cwd or self.cwd,
            permission_mode=self.options.permission_mode,
            is_non_interactive=True,  # 子 agent 不弹交互
            max_turns=max_turns,
            client_config=self.client_config,
            allowed_tools=allowed_tools,
            disallowed_tools=disallowed_tools,
            can_use_tool=can_use_tool,
            custom_system_prompt=system_prompt,
            append_system_prompt=append_system_prompt,
            is_subagent=True,
        )
        sub_engine = QueryEngine(sub_opts)
        # E2 修复:子 agent 继承父引擎的 denial_tracking(共享 3/20 拒绝预算,
        # 避免子 agent 重置计数绕过上限)与 fallback_model(共享降级链,避免
        # 重复解析 + 保证父子降级一致)。原版经 cacheSafeParams 透传。
        sub_engine.denial_tracking = self.denial_tracking
        sub_engine.fallback_model = self.fallback_model
        # E2/RC-2:共享父引擎已连接的 MCP manager(避免子 agent 重复连接全部 server
        # 的开销,与原版 forked agent 继承 mcpClients 一致)。须同时置 _mcp_connected
        # 跳过子 engine 的惰性 _connect_mcp(否则会 new MCPClientManager 覆盖共享引用)。
        # 安全性:子 agent 经 await 串行运行(与父循环非并发);extractMemories 等
        # fire-and-forget 后台任务用受限 allowed_tools 不触 MCP,故无并发写缓存。
        if self.mcp_manager is not None and self._mcp_connected:
            sub_engine.mcp_manager = self.mcp_manager
            sub_engine._mcp_connected = True
        # P5-3 修复:原 spawn_subagent 收 parent_context 却完全不读其 messages,
        # sub_engine.messages 恒为 [],extractMemories 等 forked agent 看不到对话
        # 历史。原版 runForkedAgent 经 cacheSafeParams 共享父对话上下文。这里把
        # parent_context.messages 灌入 sub_engine.messages(浅拷贝避免污染父列表),
        # run(prompt) 会再追加本次 fork 的 user 消息(extraction/dream prompt)。
        if parent_context is not None:
            parent_msgs = getattr(parent_context, "messages", None) or []
            sub_engine.messages = list(parent_msgs)
        # 注入子 agent 系统提示
        sub_events = await sub_engine.run(prompt)
        # 提取最终 assistant 文本
        report = self._extract_subagent_report(sub_events)
        # P5-14 修复:携带子 agent token usage 供 workflow budget 记账。
        # _SubagentReport 是 str 子类,所有当 str 用的调用方不受影响;workflow
        # _make_run_agent 经 getattr(report,'usage') 取统计填 AgentRunResult,
        # engine agent() 再取 output_tokens 充 budget(此前恒 0,budget 永不计费)。
        u = sub_engine.cost_tracker.total_usage
        usage = {
            "input_tokens": getattr(u, "input_tokens", 0),
            "output_tokens": getattr(u, "output_tokens", 0),
            "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", 0),
            "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0),
        }
        return _SubagentReport(report, usage=usage)

    def _extract_subagent_report(self, events: list[dict]) -> str:
        """从子 agent 事件提取最终 assistant 文本。"""
        texts: list[str] = []
        for ev in events:
            if ev.get("type") == "assistant":
                msg = ev.get("message")
                if msg and isinstance(msg, Message):
                    content = msg.message.get("content", [])
                    if isinstance(content, list):
                        for b in content:
                            if isinstance(b, dict) and b.get("type") == "text":
                                texts.append(b.get("text", ""))
        return "\n".join(t for t in texts if t).strip() or "[subagent produced no text output]"

    # ── Goal 持续驱动(P5)──────────────────────────────────────
    def _goal_transcript_path(self) -> str | None:
        return str(self.storage.path) if hasattr(self.storage, "path") else None

    def _charge_goal_tokens(self) -> None:
        """把本轮新增 output token 记入 goal 预算。"""
        from ccp.services.goal import get_goal, update_goal_tokens

        g = get_goal(self.session_id)
        if g is None:
            return
        total_out = self.cost_tracker.total_usage.output_tokens
        delta = total_out - self._goal_last_output_tokens
        self._goal_last_output_tokens = total_out
        if delta > 0:
            update_goal_tokens(delta, self.session_id)

    def goal_continue_step(self) -> str | None:
        """每轮查询后调用:返回下一轮应注入的 goal prompt,或 None(不继续)。
        对应原版 useGoalContinuation 的决策(简化:无 UI/queue)。"""
        from ccp.services.goal import (
            get_goal,
            increment_goal_turns,
            mark_goal_max_turns_reached,
            persist_current_goal,
        )
        from ccp.services.goal.prompts import build_budget_limit_prompt, build_continuation_prompt
        from ccp.services.goal.state import MAX_GOAL_TURNS

        g = get_goal(self.session_id)
        if g is None:
            self._goal_budget_fired = False
            return None
        if g.status == "budget_limited":
            if not self._goal_budget_fired:
                self._goal_budget_fired = True
                return build_budget_limit_prompt(g)
            return None
        if g.status != "active":
            return None
        if g.turns_executed >= MAX_GOAL_TURNS:
            mark_goal_max_turns_reached(self.session_id)
            persist_current_goal(self.session_id, self._goal_transcript_path())
            return None
        # 重置 budget_fired(回到 active)
        self._goal_budget_fired = False
        increment_goal_turns(self.session_id)
        persist_current_goal(self.session_id, self._goal_transcript_path())
        return build_continuation_prompt(g)
