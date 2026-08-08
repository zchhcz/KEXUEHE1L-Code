"""REPL 主循环。对应原版 src/screens/REPL.tsx。

用 prompt_toolkit 读输入,rich 渲染输出。
流程:读输入 -> 分发(斜杠命令 vs 用户消息) -> 跑 engine -> 渲染事件。
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from rich.console import Console

from ccp.commands.builtin import _ExitSignal
from ccp.commands.base import PromptCommand
from ccp.commands.registry import get_command, get_commands, is_slash_command, register_builtins
from ccp.engine import EngineOptions, QueryEngine
from ccp.permissions.permissions import make_can_use_tool_callback
from ccp.repl.renderer import EventRenderer, _summarize_input
from ccp.config.auth import apply_login_to_env, is_logged_in
from ccp.services.voice import is_voice_mode_enabled


class REPL:
    """交互式 REPL。对应原版 REPL 屏幕。"""

    # Shift+Tab 循环顺序(对应原版 default -> acceptEdits -> plan -> bypassPermissions)
    _MODE_CYCLE: tuple[str, ...] = ("default", "acceptEdits", "plan", "bypassPermissions")
    # 提示符徽标:(label, ANSI 色)。default 不在此表 -> 不显示徽标。
    _MODE_BADGE: dict[str, tuple[str, str]] = {
        "acceptEdits": ("accept-edits", "ansigreen"),
        "plan": ("plan", "ansicyan"),
        "bypassPermissions": ("bypass", "ansired"),
    }

    def __init__(self, engine: QueryEngine, console: Console | None = None):
        self.engine = engine
        self.console = console or Console()
        self.renderer = EventRenderer(self.console)
        register_builtins()
        self._commands = [f"/{c.name}" for c in get_commands()]
        self._session = PromptSession()
        # Shift+Tab 循环权限模式(对应原版 cycleModeShortcut)。键绑定在 prompt
        # 激活时消费 BackTab 事件:推进 engine.options.permission_mode,下一轮 run()
        # 经 _build_permission_context() 重读,新模式立即生效(无需重启)。
        self._kb = KeyBindings()

        @self._kb.add(Keys.BackTab)
        def _cycle_mode(event):  # noqa: ANN001
            self._cycle_permission_mode()
            event.app.invalidate()  # 刷新提示符徽标

        # Ctrl+O:切换 thinking 折叠/展开(对应原版 app:toggleTranscript)。
        # 切换 renderer.verbose_thinking,影响后续 thinking 渲染;状态经 _prompt_message
        # 徽标即时反馈(同 Shift+Tab,invalidate 重绘提示符,不直接 print 避免破坏输入行)。
        @self._kb.add(Keys.ControlO)
        def _toggle_thinking(event):  # noqa: ANN001
            self.renderer.verbose_thinking = not self.renderer.verbose_thinking
            event.app.invalidate()  # 刷新提示符徽标(thinking 状态)
        # RC-3/M5:注入交互式权限确认回调。原 engine._build_can_use_tool 对交互
        # 模式返回无 prompt_fn 的回调(make_can_use_tool_callback(auto_allow=False)),
        # Ask 经 can_use_tool 走 "No prompt_fn -> Deny" 分支,致 REPL 无法执行任何
        # 非只读工具(只读工具 perm=Allow 直放)。这里注入 console y/n 回调使
        # default/acceptEdits 模式的 Ask 真正触达用户。
        if getattr(self.engine.options, "can_use_tool", None) is None:
            self.engine.options.can_use_tool = make_can_use_tool_callback(
                prompt_fn=self._prompt_permission
            )

    def _prompt_permission(self, tool, args, message) -> str:
        """交互式权限确认(y/n)。对应原版 permission prompt UI。

        同步阻塞事件循环 -- 仅在工具调用边界(轮间)触发,此时无流式输出在途,
        单用户 REPL 阻塞可接受。
        """
        # 参数预览:Bash 显示 command,文件工具显示 path
        preview = ""
        if isinstance(args, dict):
            for k in ("command", "file_path", "path"):
                v = args.get(k)
                if v:
                    s = str(v)
                    if len(s) > 200:
                        s = s[:200] + "…"
                    preview = f"\n[dim]{k}: {s}[/dim]"
                    break
        try:
            resp = self.console.input(
                f"\n[yellow]⚠ Permission needed[/yellow] for [bold]{tool.name}[/bold]"
                + (f": {message}" if message else "")
                + f"{preview}\nAllow? [y/N]: "
            ).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "deny"
        return "allow" if resp in ("y", "yes") else "deny"

    def _cycle_permission_mode(self) -> None:
        """Shift+Tab 推进权限模式到循环序列的下一项。

        engine.run() 每轮调 _build_permission_context() 重读 options.permission_mode,
        故轮间改值下一轮立即生效。当前模式不在循环序列内(如 dontAsk/auto)时
        回到 default。
        """
        cur = self.engine.options.permission_mode
        try:
            i = self._MODE_CYCLE.index(cur)
        except ValueError:
            i = -1  # 未知模式 -> 下一项为 default
        self.engine.options.permission_mode = self._MODE_CYCLE[(i + 1) % len(self._MODE_CYCLE)]

    def _prompt_message(self):
        """动态提示符(含彩色权限模式徽标 + thinking 展开状态)。prompt_toolkit 在每次渲染时调用。

        default 不显示模式徽标;其他模式显示彩色 label。verbose_thinking 开启时
        附 cyan "thinking" 徽标(对应原版 transcript 模式的可见状态)。
        """
        mode = self.engine.options.permission_mode
        badge = self._MODE_BADGE.get(mode)
        parts = ["\n"]
        if badge is not None:
            label, color = badge
            parts.append(f"<{color}>{label}</{color}> ")
        if self.renderer.verbose_thinking:
            parts.append("<ansicyan>thinking</ansicyan> ")
        parts.append("> ")
        return HTML("".join(parts))

    async def _capture_voice_input(self) -> str | None:
        """voice 模式:录音 + 转写,返回识别文本。失败返回 None(回退文本输入)。
        对应原版 voiceMode 下 REPL 用 audio-capture + ASR 填输入。capture/transcribe
        均为同步阻塞调用,放线程池避免阻塞事件循环。"""
        from ccp.services.voice import (
            capture_utterance,
            is_asr_configured,
            transcribe_audio,
        )

        if not is_asr_configured():
            return None
        self.console.print("[dim]Recording... (speak now, up to 8s)[/dim]")
        audio = await asyncio.to_thread(capture_utterance)
        if not audio:
            return None
        text = await asyncio.to_thread(transcribe_audio, audio)
        return text.strip() if text else None

    async def run(self) -> None:
        """主循环。"""
        # G5 修复:Windows GBK 终端对 emoji/CJK rich 输出 UnicodeEncodeError,
        # 与 print_mode 一致强制 stdout UTF-8(print_mode.py:21 已有,REPL 缺)
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        self._print_banner()
        if not is_logged_in():
            self.console.print(
                "[yellow]No API key configured. Run [bold]/login[/bold] or set "
                "KEXUEHE1L_API_KEY env var.[/yellow]\n"
            )
        while True:
            try:
                user_input = None
                # voice 模式:先录音转写填输入;失败回退文本输入
                if is_voice_mode_enabled():
                    try:
                        user_input = await self._capture_voice_input()
                    except Exception:
                        user_input = None
                    if user_input:
                        # 回显识别文本,让用户确认 ASR 结果
                        self.console.print(f"[dim]> {user_input}[/dim]")
                if not user_input:
                    user_input = await self._session.prompt_async(
                        self._prompt_message,
                        completer=WordCompleter(self._commands, sentence=True),
                        key_bindings=self._kb,
                    )
            except (EOFError, KeyboardInterrupt):
                self.console.print("[dim]bye[/dim]")
                return
            user_input = user_input.strip()
            if not user_input:
                continue
            try:
                await self._handle_input(user_input)
            except _ExitSignal:
                self.console.print("[dim]bye[/dim]")
                return
            except KeyboardInterrupt:
                self.console.print("[dim]✗ interrupted[/dim]")
                self.engine.interrupt()
            except Exception as e:  # noqa: BLE001
                self.console.print(f"[red]Error: {e}[/red]")

    def _print_banner(self) -> None:
        from ccp import __version__
        from ccp.utils.model import render_model_name

        # KEXUEHE1LCode 字符画 (figlet slant 字体, 纯 ASCII 避免 Windows GBK 终端乱码;
        # raw string 保留反斜杠, 否则 \b / \_ 等会被当作转义)
        _art = r"""    __ __ _______  ____  __________  _____________    ______          __
   / //_// ____/ |/ / / / / ____/ / / / ____<  / /   / ____/___  ____/ /__
  / ,<  / __/  |   / / / / __/ / /_/ / __/  / / /   / /   / __ \/ __  / _ \
 / /| |/ /___ /   / /_/ / /___/ __  / /___ / / /___/ /___/ /_/ / /_/ /  __/
/_/ |_/_____//_/|_\____/_____/_/ /_/_____//_/_____/\____/\____/\__,_/\___/"""
        # style= 直接上色, 不走 markup 解析, art 中的 < / | 等字符原样输出
        self.console.print(_art, style="rgb(96,165,250)")
        self.console.print(
            f"[bold]KEXUEHE1LCode Python[/bold] v{__version__}  "
            f"model: {self.engine.model} ({render_model_name(self.engine.model)})\n"
            f"[dim]Type /help for commands. Shift+Tab cycles permission mode, Ctrl+O folds thinking, Ctrl+C to interrupt, /exit to quit.[/dim]"
        )

    async def _handle_input(self, user_input: str) -> None:
        """分发:斜杠命令或用户消息。对应原版 processUserInput。"""
        if is_slash_command(user_input):
            await self._run_command(user_input)
        else:
            await self._run_query(user_input)

    async def _run_command(self, user_input: str) -> None:
        """执行斜杠命令。对应原版 processSlashCommand。"""
        parts = user_input.strip().split(None, 1)
        name = parts[0].lstrip("/")
        args = parts[1] if len(parts) > 1 else ""
        cmd = get_command(name)
        if cmd is None:
            self.console.print(f"[red]Unknown command: /{name}[/red]  (try /help)")
            return
        # 上下文给命令提供 engine + renderer 引用
        ctx = _CommandContext(self.engine, self.renderer)
        # PromptCommand 无 call 方法,只注入 prompt 交 LLM 处理(C1 修复:
        # 原无条件 cmd.call(args, ctx) 对 PromptCommand 抛 AttributeError,
        # 致 /commit /review 等全部崩溃)
        if isinstance(cmd, PromptCommand):
            prompt = cmd.resolve_prompt(args, ctx)
            if isinstance(prompt, str) and prompt.strip():
                await self._run_query(prompt)
            return
        result = cmd.call(args, ctx)
        if asyncio.iscoroutine(result):
            result = await result
        if isinstance(result, str):
            self.console.print(result)
        elif hasattr(result, "value") and result.value:
            self.console.print(result.value)
        # /goal set|resume|continue 触发 goal 续轮
        if hasattr(result, "should_goal_query") and result.should_goal_query:
            def on_event(event: dict):
                self.renderer.render_event(event)
            try:
                await self._goal_continuation_loop(on_event)
            finally:
                self.renderer.flush()

    async def _run_query(self, user_input: str) -> None:
        """跑一轮查询。对应原版 onQuerySubmit + goal 持续驱动循环。"""
        # 渲染事件回调
        def on_event(event: dict):
            self.renderer.render_event(event)

        try:
            await self.engine.run(user_input, on_event=on_event)
            # Goal 持续驱动:goal active 时跨轮自动注入 continuation prompt
            await self._goal_continuation_loop(on_event)
        finally:
            self.renderer.flush()

    async def _goal_continuation_loop(self, on_event) -> None:
        """goal active 时自动续轮,直到完成/阻塞/中断/max_turns。"""
        from ccp.services.goal import get_goal

        # 无 goal 直接返回(避免每轮无谓调用)
        if get_goal(self.engine.session_id) is None:
            return
        while not self.engine._abort.is_set():
            prompt = self.engine.goal_continue_step()
            if prompt is None:
                break
            try:
                await self.engine.run(prompt, on_event=on_event)
            except KeyboardInterrupt:
                self.engine.interrupt()
                break


class _CommandContext:
    """给斜杠命令的上下文,暴露 engine 与 renderer。"""

    def __init__(self, engine: QueryEngine, renderer=None):
        self.engine = engine
        self.renderer = renderer


def run_repl(options: EngineOptions) -> None:
    """启动 REPL。对应原版 replLauncher。"""
    apply_login_to_env()
    # 初始化 Sentry(对应原版 init.ts initSentry);幂等,无 DSN 时 no-op
    try:
        from ccp.services.analytics import init_sentry

        init_sentry()
    except Exception:
        pass
    engine = QueryEngine(options)
    repl = REPL(engine)
    try:
        asyncio.run(repl.run())
    except KeyboardInterrupt:
        pass
