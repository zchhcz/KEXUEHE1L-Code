"""内置核心命令。对应原版 src/commands/* 各 index.ts。

核心命令:help / clear / compact / cost / config / model / resume / init / status / exit / login / doctors。
分两类:PromptCommand(注入 prompt 由 LLM 处理)与 LocalCommand(本地执行)。
"""

from __future__ import annotations

import os
from typing import Any

from ccp.commands.base import Command, LocalCommand, LocalCommandResult, PromptCommand
from ccp.commands.registry import get_commands


def build_builtin_commands() -> list[Command]:
    """构造内置命令列表。对应原版 commands.ts 的 getCommands。"""
    cmds: list[Command] = []

    # ── help ── 对应 src/commands/help
    def help_call(args: str, context: Any) -> LocalCommandResult:
        cmds_list = get_commands()
        lines = ["Available commands:", ""]
        for c in cmds_list:
            if c.is_hidden:
                continue
            hint = f" {c.argument_hint}" if c.argument_hint else ""
            lines.append(f"  /{c.name}{hint:<20} - {c.description}")
        return LocalCommandResult(type="text", value="\n".join(lines))

    cmds.append(LocalCommand(
        name="help", description="Show available commands and usage",
        call=help_call, aliases=["?"],
    ))

    # ── clear ── 对应 src/commands/clear
    def clear_call(args: str, context: Any) -> LocalCommandResult:
        engine = _get_engine(context)
        if engine is not None:
            engine.messages.clear()
            engine.storage.reset()
        return LocalCommandResult(type="text", value="[context cleared]")

    cmds.append(LocalCommand(
        name="clear", description="Clear conversation history and free up context",
        call=clear_call,
    ))

    # ── compact ── 对应 src/commands/compact (P4:走 compact_conversation)
    async def compact_call(args: str, context: Any) -> LocalCommandResult:
        engine = _get_engine(context)
        if engine is None or not engine.messages:
            return LocalCommandResult(type="text", value="[nothing to compact]")
        from ccp.services.compact.compact import compact_conversation, build_post_compact_messages
        from ccp.services.compact.token_estimation import estimate_message_tokens

        before_tokens = estimate_message_tokens(engine.messages)
        result = await compact_conversation(
            engine.messages,
            client_config=engine.client_config, model=engine.model,
            suppress_follow_up=False, is_auto_compact=False,
            transcript_path=str(engine.storage.path) if hasattr(engine.storage, "path") else None,
            cwd=engine.cwd,
        )
        new_msgs = build_post_compact_messages(result)
        engine.messages[:] = new_msgs
        after_tokens = estimate_message_tokens(engine.messages)
        return LocalCommandResult(
            type="text",
            value=f"[compacted: {before_tokens} -> {after_tokens} est tokens, "
                  f"{len(new_msgs)} messages]",
        )

    cmds.append(LocalCommand(
        name="compact", description="Clear conversation history but keep a summary in context",
        call=compact_call,
    ))

    # ── cost ── 对应 src/commands/cost (alias of usage)
    def cost_call(args: str, context: Any) -> LocalCommandResult:
        engine = _get_engine(context)
        if engine is None:
            return LocalCommandResult(type="text", value="(no engine)")
        text = engine.cost_tracker.format_total_cost()
        return LocalCommandResult(type="text", value=text)

    cmds.append(LocalCommand(
        name="cost", description="Show token usage and cost so far", call=cost_call,
        aliases=["usage"],
    ))

    # ── config ── 对应 src/commands/config
    def config_call(args: str, context: Any) -> LocalCommandResult:
        from ccp.config.settings import get_initial_settings, get_user_settings

        s = get_initial_settings(os.getcwd())
        lines = [
            "Current configuration:",
            f"  Model: {s.model or '(default)'}",
            f"  Permission mode: {s.permission_mode}",
            f"  Additional directories: {', '.join(s.additional_directories) or '(none)'}",
            f"  Language: {s.language or '(auto)'}",
            "",
            "Settings files:",
            f"  User: ~/.claude/settings.json",
            f"  Project: .claude/settings.json",
        ]
        if args.strip() == "list":
            lines.append("")
            lines.append("Raw user settings:")
            lines.append(_format_json(get_user_settings()))
        return LocalCommandResult(type="text", value="\n".join(lines))

    cmds.append(LocalCommand(
        name="config", description="Manage configuration (view/edit settings)",
        call=config_call, argument_hint="[list]",
    ))

    # ── model ── 对应 src/commands/model (部分;模型切换)
    def model_call(args: str, context: Any) -> LocalCommandResult:
        engine = _get_engine(context)
        from ccp.utils.model import (
            HAIKU_45, OPUS_47, SONNET_46, get_main_loop_model, parse_user_specified_model,
            render_model_name,
        )

        if not args.strip():
            cur = engine.model if engine else get_main_loop_model()
            return LocalCommandResult(type="text", value=(
                f"Current model: {cur} ({render_model_name(cur)})\n"
                f"Available: opus ({OPUS_47}), sonnet ({SONNET_46}), haiku ({HAIKU_45})"
            ))
        new_model = parse_user_specified_model(args.strip())
        if engine:
            engine.model = new_model
            os.environ["KEXUEHE1L_MODEL"] = new_model
        return LocalCommandResult(
            type="text", value=f"Model set to: {new_model} ({render_model_name(new_model)})"
        )

    cmds.append(LocalCommand(
        name="model", description="Show or set the current model",
        call=model_call, argument_hint="[opus|sonnet|haiku|<id>]",
    ))

    # ── resume ── 对应 src/commands/resume (列出可恢复会话)
    def resume_call(args: str, context: Any) -> LocalCommandResult:
        from ccp.session.storage import SessionStorage

        sessions = SessionStorage.list_sessions(os.getcwd())
        if not sessions:
            return LocalCommandResult(type="text", value="[no saved sessions in this directory]")
        lines = ["Saved sessions (most recent first):", ""]
        import datetime

        for i, s in enumerate(sessions[:10], 1):
            ts = datetime.datetime.fromtimestamp(s["mtime"]).strftime("%Y-%m-%d %H:%M")
            lines.append(f"  {i}. {s['session_id']}  ({ts})")
        lines.append("")
        lines.append("Use: --resume <session-id>  (restart with a session id to load it)")
        return LocalCommandResult(type="text", value="\n".join(lines))

    cmds.append(LocalCommand(
        name="resume", description="List resumable sessions for this directory",
        call=resume_call,
    ))

    # ── init ── 对应 src/commands/init (生成 CLAUDE.md)
    def init_call(args: str, context: Any) -> LocalCommandResult:
        path = os.path.join(os.getcwd(), "CLAUDE.md")
        if os.path.exists(path):
            return LocalCommandResult(type="text", value=f"CLAUDE.md already exists: {path}")
        template = (
            "# CLAUDE.md\n\n"
            "This file provides guidance to KEXUEHE1LCode when working in this repository.\n\n"
            "## Project overview\n\n"
            "(Describe what this project does.)\n\n"
            "## Build & test commands\n\n"
            "- `npm run build`\n- `npm test`\n\n"
            "## Code style\n\n"
            "(Describe conventions.)\n"
        )
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(template)
            return LocalCommandResult(type="text", value=f"Created {path}")
        except Exception as e:
            return LocalCommandResult(type="text", value=f"Error: {e}")

    cmds.append(LocalCommand(
        name="init", description="Initialize a new CLAUDE.md in this directory",
        call=init_call,
    ))

    # ── status ── 对应 src/commands/status (P4:增 token warning + mcp + denial)
    def status_call(args: str, context: Any) -> LocalCommandResult:
        engine = _get_engine(context)
        from ccp.utils.model import get_api_provider, render_model_name

        lines = [
            "Session status:",
            f"  Session ID: {engine.session_id if engine else '(none)'}",
            f"  Model: {engine.model if engine else '?'}",
            f"  Provider: {get_api_provider()}",
            f"  Messages: {len(engine.messages) if engine else 0}",
            f"  Working dir: {os.getcwd()}",
        ]
        if engine:
            lines.append(f"  Total cost: ${engine.cost_tracker.total_cost_usd:.4f}")
            # token warning state
            try:
                from ccp.services.compact.auto_compact import (
                    calculate_token_warning_state, get_auto_compact_threshold,
                )
                from ccp.services.compact.token_estimation import estimate_message_tokens
                tok = estimate_message_tokens(engine.messages)
                ws = calculate_token_warning_state(tok, engine.model)
                pct = (100 - ws.percent_left) if ws.percent_left else 0
                thr = get_auto_compact_threshold(engine.model)
                lines.append(f"  Context: ~{tok} tokens ({pct}% used, auto-compact @ {thr})")
                if ws.is_above_auto_compact_threshold:
                    lines.append("  ⚠ above auto-compact threshold")
                if ws.is_at_blocking_limit:
                    lines.append("  ⚠ at blocking limit")
            except Exception:
                pass
            # MCP 连接
            if getattr(engine, "mcp_manager", None) is not None:
                connected = engine.mcp_manager.connected_clients()
                lines.append(f"  MCP servers: {len(connected)} connected")
            # denial tracking
            dt = getattr(engine, "denial_tracking", None)
            if dt is not None and (dt.consecutive_denials or dt.total_denials):
                lines.append(f"  Denials: {dt.consecutive_denials} consecutive / {dt.total_denials} total")
        else:
            lines.append("  Total cost: $0")
        return LocalCommandResult(type="text", value="\n".join(lines))

    cmds.append(LocalCommand(
        name="status", description="Show current session status", call=status_call,
    ))

    # ── exit ── 对应 src/commands/exit
    def exit_call(args: str, context: Any) -> LocalCommandResult:
        raise _ExitSignal()

    cmds.append(LocalCommand(
        name="exit", description="Exit the REPL", call=exit_call, aliases=["quit"],
    ))

    # ── login ── 对应 src/commands/login
    async def login_call(args: str, context: Any) -> LocalCommandResult:
        from ccp.config.auth import prompt_login

        cfg = await prompt_login()
        if cfg:
            return LocalCommandResult(type="text", value=f"[login configured: {cfg.base_url}]")
        return LocalCommandResult(type="text", value="[login cancelled]")

    cmds.append(LocalCommand(
        name="login", description="Configure API provider (Anthropic Compatible)",
        call=login_call,
    ))

    # ── doctors ── 对应 src/commands/doctor
    def doctor_call(args: str, context: Any) -> LocalCommandResult:
        from ccp.config.auth import is_logged_in
        from ccp.utils.model import get_api_provider

        lines = [
            "Environment diagnostics:",
            f"  Logged in: {is_logged_in()}",
            f"  Provider: {get_api_provider()}",
            f"  Python: {__import__('sys').version.split()[0]}",
            f"  Platform: {os.name}",
        ]
        # 依赖检查
        for mod in ("httpx", "rich", "prompt_toolkit", "pydantic", "anyio"):
            try:
                __import__(mod)
                lines.append(f"  {mod}: OK")
            except Exception as e:
                lines.append(f"  {mod}: MISSING ({e})")
        return LocalCommandResult(type="text", value="\n".join(lines))

    cmds.append(LocalCommand(
        name="doctor", description="Run environment diagnostics", call=doctor_call,
        aliases=["doctors"],
    ))

    # ── permissions ── 对应原版 /permissions(查看/设置运行时权限模式)
    # Shift+Tab 循环的显式兜底:终端不识别 BackTab 序列,或脚本/headless 场景用。
    _VALID_PERM_MODES = ("default", "acceptEdits", "plan", "bypassPermissions", "dontAsk")

    def permissions_call(args: str, context: Any) -> LocalCommandResult:
        engine = _get_engine(context)
        if engine is None:
            return LocalCommandResult(type="text", value="(no engine)")
        args = args.strip()
        if not args:
            return LocalCommandResult(
                type="text",
                value=f"Permission mode: {engine.options.permission_mode}\n"
                      f"Valid: {', '.join(_VALID_PERM_MODES)}",
            )
        # /permissions set <mode> 或 /permissions <mode>
        parts = args.split(None, 1)
        new = parts[1].strip() if parts[0] == "set" and len(parts) > 1 else parts[0]
        if new not in _VALID_PERM_MODES:
            return LocalCommandResult(
                type="text",
                value=f"Invalid mode: {new}. Valid: {', '.join(_VALID_PERM_MODES)}",
            )
        engine.options.permission_mode = new
        return LocalCommandResult(type="text", value=f"Permission mode set to {new}")

    cmds.append(LocalCommand(
        name="permissions", description="Show or set permission mode (Shift+Tab to cycle)",
        call=permissions_call, argument_hint="[set <mode>]",
    ))

    # ── thinking ── 切换 thinking 折叠/展开(Ctrl+O 的命令兜底)
    # 终端不识别 Ctrl+O,或想显式设置时用。无参切换;on/off 显式。
    def thinking_call(args: str, context: Any) -> LocalCommandResult:
        renderer = getattr(context, "renderer", None)
        if renderer is None:
            return LocalCommandResult(
                type="text", value="(thinking toggle only available in interactive REPL)"
            )
        arg = args.strip().lower()
        if arg in ("on", "expand", "expanded", "verbose"):
            renderer.verbose_thinking = True
        elif arg in ("off", "fold", "folded", "collapse"):
            renderer.verbose_thinking = False
        else:
            renderer.verbose_thinking = not renderer.verbose_thinking  # 切换
        state = "expanded" if renderer.verbose_thinking else "folded"
        return LocalCommandResult(type="text", value=f"Thinking: {state} (ctrl+o to toggle)")

    cmds.append(LocalCommand(
        name="thinking", description="Toggle thinking fold/expand (Ctrl+O)",
        call=thinking_call, argument_hint="[on|off]",
    ))

    # ── prompt 命令示例:explore ── 注入 prompt 由 LLM 处理
    cmds.append(PromptCommand(
        name="explain",
        description="Explain the selected code or topic",
        prompt=lambda args, ctx: f"Explain the following in detail:\n\n{args}" if args else "Explain the current codebase structure.",
    ))

    return cmds


class _ExitSignal(Exception):
    """REPL 退出信号(对应原版 exit 命令)。"""


def _get_engine(context: Any):
    """从上下文取 QueryEngine。"""
    if context is None:
        return None
    return getattr(context, "engine", None) or (context if hasattr(context, "model") else None)


def _format_json(obj: dict) -> str:
    import json

    return json.dumps(obj, indent=2, ensure_ascii=False)
