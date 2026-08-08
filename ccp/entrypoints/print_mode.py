"""非交互 --print 模式。对应原版 -p/--print 路径。

一次性查询:不进 REPL,跑 query() 收集结果,按 output_format 输出到 stdout。
"""

from __future__ import annotations

import asyncio
import json
import sys

from ccp.engine import EngineOptions, QueryEngine
from ccp.repl.renderer import EventRenderer


def run_print(prompt: str, options: EngineOptions, *, output_format: str = "text") -> int:
    """非交互一次性查询。"""
    # Windows 默认 stdout 编码(GBK)无法编码 emoji 等字符 -> 重配为 UTF-8 容错,
    # 避免 rich legacy 渲染器 UnicodeEncodeError(对应原版 ink 的 unicode 终端假设)。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    # 初始化 Sentry(对应原版 init.ts initSentry);幂等,无 DSN 时 no-op
    try:
        from ccp.services.analytics import init_sentry

        init_sentry()
    except Exception:
        pass
    options.is_non_interactive = True
    engine = QueryEngine(options)

    if not prompt:
        print("[no prompt provided]", file=sys.stderr)
        return 1

    if output_format == "stream-json":
        return asyncio.run(_run_stream_json(engine, prompt))
    return asyncio.run(_run_text(engine, prompt, json_output=(output_format == "json")))


async def _run_text(engine: QueryEngine, prompt: str, *, json_output: bool) -> int:
    """text/json 模式:收集完整结果输出。"""
    from rich.console import Console

    console = Console(quiet=json_output)  # json 模式静默渲染
    # print 模式非交互:thinking 展开显示完整内容(verbose_thinking=True),
    # 不显示 "(ctrl+o to expand)" 折叠提示(无法交互展开)。
    renderer = EventRenderer(console, verbose_thinking=True, interactive=False)

    def on_event(event: dict):
        if json_output:
            return
        renderer.render_event(event)

    await engine.run(prompt, on_event=on_event)
    renderer.flush()

    if json_output:
        result = _build_json_result(engine)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


async def _run_stream_json(engine: QueryEngine, prompt: str) -> int:
    """stream-json 模式:逐事件输出 NDJSON。对应原版 stream-json 输出格式。"""
    import sys

    def on_event(event: dict):
        # 输出每个事件为 JSON 行
        line = json.dumps(event, ensure_ascii=False, default=str)
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    await engine.run(prompt, on_event=on_event)
    return 0


def _build_json_result(engine: QueryEngine) -> dict:
    """构造 json 输出结果。"""
    # 提取所有 assistant 文本
    texts: list[str] = []
    for msg in engine.messages:
        if msg.type != "assistant":
            continue
        content = msg.message.get("content", [])
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "text":
                    texts.append(b.get("text", ""))
    return {
        "type": "result",
        "result": "\n".join(texts),
        "usage": {
            "input_tokens": engine.cost_tracker.total_usage.input_tokens,
            "output_tokens": engine.cost_tracker.total_usage.output_tokens,
            "cache_read_input_tokens": engine.cost_tracker.total_usage.cache_read_input_tokens,
            "cache_creation_input_tokens": engine.cost_tracker.total_usage.cache_creation_input_tokens,
        },
        "total_cost_usd": engine.cost_tracker.total_cost_usd,
        "session_id": engine.session_id,
    }
