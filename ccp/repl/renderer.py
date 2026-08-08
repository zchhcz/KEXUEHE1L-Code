"""事件渲染。对应原版 src/components/ 的各种渲染组件(用 rich 替代 React/Ink)。

把 query() yield 的 UI 事件渲染到终端:
- assistant_text: 流式文本(Live 逐字)
- assistant_thinking: 暗淡斜体思维
- tool_use_start/tool_use_complete: 工具调用卡片
- tool_result: 工具结果(截断)
- warning / error
"""

from __future__ import annotations

import json
from typing import Any

from rich.console import Console, Group
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text


class EventRenderer:
    """把 query 事件渲染到 rich Console。"""

    def __init__(self, console: Console | None = None, *, show_thinking: bool = True,
                 verbose_thinking: bool = False, interactive: bool = True):
        self.console = console or Console()
        self.show_thinking = show_thinking
        # thinking 折叠态:False=折叠(仅 ∴ Thinking 标签),True=展开(完整内容)。
        # 对应原版 AssistantThinkingMessage 的 verbose 旗标(Ctrl+O transcript 模式)。
        self.verbose_thinking = verbose_thinking
        # 交互模式(REPL)折叠标签附 "(ctrl+o to expand)" 提示;print 模式无此提示。
        self.interactive = interactive
        # 流式文本缓冲(当前 assistant 文本块)
        self._text_buffer: list[str] = []
        self._in_text = False
        # thinking 缓冲
        self._thinking_buffer: list[str] = []
        self._in_thinking = False

    def render_event(self, event: dict) -> None:
        """渲染单个事件。"""
        etype = event.get("type")

        # 切换块时先 flush 文本缓冲
        if etype not in ("assistant_text",) and self._in_text:
            self._flush_text()
        if etype not in ("assistant_thinking",) and self._in_thinking:
            self._flush_thinking()

        if etype == "assistant_text":
            self._text_buffer.append(event.get("text", ""))
            self._in_text = True
        elif etype == "assistant_thinking":
            self._thinking_buffer.append(event.get("thinking", ""))
            self._in_thinking = True
        elif etype == "tool_use_start":
            self._render_tool_use_start(event)
        elif etype == "tool_use_complete":
            self._render_tool_use_complete(event)
        elif etype == "tool_result":
            self._render_tool_result(event)
        elif etype == "assistant":
            # 完整消息(兜底,文本已流式渲染过)
            pass
        elif etype == "message_start":
            pass  # 静默
        elif etype == "warning":
            self.console.print(f"[dim yellow]⚠ {event.get('message','')}[/dim yellow]")
        elif etype == "error":
            self.console.print(f"[bold red]✗ {event.get('error','error')}[/bold red]")
        elif etype == "done":
            self._render_done(event)
        # 其他静默

    def flush(self) -> None:
        """流结束后 flush 缓冲。"""
        if self._in_text:
            self._flush_text()
        if self._in_thinking:
            self._flush_thinking()

    def _flush_text(self) -> None:
        text = "".join(self._text_buffer).strip()
        self._text_buffer.clear()
        self._in_text = False
        if text:
            # markdown 渲染
            try:
                self.console.print(Markdown(text))
            except Exception:
                self.console.print(text)

    def _flush_thinking(self) -> None:
        text = "".join(self._thinking_buffer).strip()
        self._thinking_buffer.clear()
        self._in_thinking = False
        if not text or not self.show_thinking:
            return
        if self.verbose_thinking:
            # 展开:完整思考内容(dim 斜体)。对应原版 verbose/transcript 模式。
            self.console.print(Text("∴ Thinking…", style="dim italic"))
            self.console.print(Text(text, style="dim italic"))
        else:
            # 折叠:仅标签行(交互模式附 ctrl+o 展开提示)。
            # 对应原版 ∴ Thinking <CtrlOToExpand/>。终端只追加,无法回看历史
            # thinking;Ctrl+O 切换后影响后续 thinking 渲染。
            hint = " (ctrl+o to expand)" if self.interactive else ""
            self.console.print(Text(f"∴ Thinking{hint}", style="dim italic"))

    def _render_tool_use_start(self, event: dict) -> None:
        name = event.get("name", "tool")
        self.console.print(f"[bold cyan]⏺ {name}[/bold cyan]", end="")

    def _render_tool_use_complete(self, event: dict) -> None:
        tu = event.get("tool_use", {})
        name = tu.get("name", "tool")
        inp = tu.get("input", {})
        # 简要参数
        summary = _summarize_input(name, inp)
        self.console.print(f" [dim]{summary}[/dim]")

    def _render_tool_result(self, event: dict) -> None:
        rb = event.get("result_block")
        is_error = getattr(rb, "is_error", False) if rb else False
        content = getattr(rb, "content", "") if rb else ""
        if isinstance(content, list):
            # 内容块列表,取文本
            parts = []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "text":
                    parts.append(b.get("text", ""))
            content = "\n".join(parts)
        text = str(content) if content is not None else ""
        if len(text) > 800:
            text = text[:800] + f"\n… [{len(text)-800} more chars]"
        style = "yellow" if is_error else "green"
        icon = "⎿"
        if text:
            self.console.print(f"  [dim]{icon}[/dim] [{style}]{text}[/{style}]")
        else:
            self.console.print(f"  [dim]{icon}[/dim] [dim](no output)[/dim]")

    def _render_done(self, event: dict) -> None:
        self.flush()
        reason = event.get("reason", "")
        if reason == "completed":
            pass  # 正常完成不打印
        elif reason == "interrupted":
            self.console.print("[dim]✗ interrupted[/dim]")
        elif reason == "max_turns":
            self.console.print("[yellow]⚠ max turns reached[/yellow]")
        elif reason == "error":
            pass  # error 已在 error 事件打印
        elif reason == "budget_exceeded":
            self.console.print("[yellow]⚠ budget limit reached[/yellow]")


def _summarize_input(name: str, inp: dict) -> str:
    """简要工具参数(一行)。"""
    if not inp:
        return ""
    if name == "Bash":
        cmd = inp.get("command", "")
        return f"$ {cmd[:80]}"
    if name in ("Read", "Write", "Edit"):
        return inp.get("file_path", "")
    if name == "Grep":
        return f'pattern={inp.get("pattern","")}'
    if name == "Glob":
        return f'pattern={inp.get("pattern","")}'
    if name == "TodoWrite":
        n = len(inp.get("todos", []))
        return f"{n} todos"
    # 通用:截断 JSON
    s = json.dumps(inp, ensure_ascii=False)
    return s[:80]


def render_permission_prompt(tool_name: str, args: dict, message: str, console: Console | None = None) -> str:
    """渲染权限确认弹窗,返回用户选择。对应原版权限确认 UI。"""
    console = console or Console()
    summary = _summarize_input(tool_name, args)
    console.print(Panel(
        f"[bold]{tool_name}[/bold]  {summary}\n[dim]{message}[/dim]",
        title="Permission required",
        border_style="yellow",
    ))
    return "allow"  # 实际选择由 REPL 的 prompt 处理
