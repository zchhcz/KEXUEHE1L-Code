"""CLI 入口。对应原版 src/entrypoints/cli.tsx + src/main.tsx。

解析 flags,分发到:
- --version 快速路径(零模块加载)
- -p/--print 非交互一次性查询
- 交互 REPL(默认)
"""

from __future__ import annotations

import argparse
import os
import sys

from ccp import __version__
from ccp.engine import EngineOptions
from ccp.utils.model import get_main_loop_model, parse_user_specified_model


def _build_parser() -> argparse.ArgumentParser:
    """对应原版 main.tsx 的 Commander.js 定义。"""
    p = argparse.ArgumentParser(
        prog="ccp",
        description="KEXUEHE1LCode Python - interactive AI coding assistant",
        add_help=True,
    )
    # 快速路径
    p.add_argument("-v", "--version", action="store_true", help="Print version and exit")
    # 非交互
    p.add_argument("-p", "--print", metavar="PROMPT", nargs="?", const="", default=None,
                   help="Run a one-shot query non-interactively and print the result")
    p.add_argument("--prompt", dest="print_prompt", metavar="PROMPT", default=None,
                   help="One-shot query prompt (alias for -p PROMPT)")
    p.add_argument("--output-format", dest="output_format", default="text",
                   choices=["text", "json", "stream-json"], help="Output format for --print")
    # 模型
    p.add_argument("--model", default=None, help="Model to use (opus|sonnet|haiku|<id>)")
    # 会话
    p.add_argument("-r", "--resume", nargs="?", const="*", default=None, metavar="SESSION_ID",
                   help="Resume a session")
    p.add_argument("-c", "--continue", dest="continue_session", action="store_true",
                   help="Continue the most recent session")
    # 权限
    p.add_argument("--permission-mode", default=None,
                   choices=["default", "acceptEdits", "plan", "bypassPermissions", "dontAsk"],
                   help="Permission mode")
    p.add_argument("--dangerously-skip-permissions", action="store_true",
                   help="Skip all permission prompts (bypass mode)")
    p.add_argument("--allowedTools", dest="allowed_tools", default=None,
                   help="Comma-separated allowed tool names")
    p.add_argument("--disallowedTools", dest="disallowed_tools", default=None,
                   help="Comma-separated disallowed tool names")
    # 控制
    p.add_argument("--max-turns", dest="max_turns", type=int, default=50, help="Max agent turns")
    p.add_argument("--max-budget-usd", dest="max_budget_usd", type=float, default=None,
                   help="Max spend in USD")
    p.add_argument("--add-dir", dest="add_dirs", action="append", default=[], help="Additional working directory")
    # 系统提示
    p.add_argument("--system-prompt", dest="system_prompt", default=None, help="Custom system prompt")
    p.add_argument("--append-system-prompt", dest="append_system_prompt", default=None,
                   help="Append to the default system prompt")
    p.add_argument("--session-id", dest="session_id", default=None, help="Specify a session ID")
    p.add_argument("--cwd", default=None, help="Working directory (default: current)")
    # daemon 模式
    p.add_argument("--daemon", action="store_true",
                   help="Run as a persistent daemon TCP server (NDJSON protocol; see --daemon-host/--daemon-port)")
    p.add_argument("--daemon-host", dest="daemon_host", default=None,
                   help="Daemon bind host (default: 127.0.0.1 or CCP_DAEMON_HOST)")
    p.add_argument("--daemon-port", dest="daemon_port", type=int, default=None,
                   help="Daemon bind port (default: 0=auto or CCP_DAEMON_PORT)")
    return p


def main(argv: list[str] | None = None) -> int:
    """主入口。对应原版 cli.tsx main()。"""
    parser = _build_parser()
    args = parser.parse_args(argv)

    # 快速路径:--version(零模块加载,对应原版)
    if args.version:
        print(f"{__version__} (KEXUEHE1LCode Python)")
        return 0

    # 应用 login 配置到 env
    from ccp.config.auth import apply_login_to_env

    apply_login_to_env()

    # 工作目录
    cwd = args.cwd or os.getcwd()
    if cwd:
        try:
            os.chdir(cwd)
        except Exception:
            pass

    # 应用 settings.env 到 process.env(对应原版 Object.assign(process.env, settings.env))
    # 合并 user(~/.claude/settings.json) < project(.claude/settings.json) <
    # local(.claude/settings.local.json) 三层 env,直接覆盖(C4 语义:settings.env
    # 应覆盖现有 shell env)。apply_login_to_env 已先 setdefault login 兜底,此处
    # settings.env 覆盖之。修复 P1 遗留:apply_env_from_settings 此前从未被调用,
    # 致 .claude/settings*.json 的 env 块不生效,只能靠 shell export。
    try:
        from ccp.config.settings import get_initial_settings, apply_env_from_settings
        apply_env_from_settings(get_initial_settings(cwd))
    except Exception:
        import logging
        logging.getLogger(__name__).warning("apply settings.env failed", exc_info=True)

    # 模型
    model = parse_user_specified_model(args.model) if args.model else get_main_loop_model()

    # 权限模式
    permission_mode = args.permission_mode or "default"
    if args.dangerously_skip_permissions:
        permission_mode = "bypassPermissions"

    # allowed/disallowed tools
    allowed_tools = _split_csv(args.allowed_tools)
    disallowed_tools = _split_csv(args.disallowed_tools)

    # 会话恢复
    session_id = args.session_id
    if args.continue_session:
        session_id = _most_recent_session(cwd)
    elif args.resume == "*":
        session_id = _most_recent_session(cwd)
    elif args.resume and args.resume != "*":
        session_id = args.resume

    options = EngineOptions(
        model=model,
        cwd=cwd,
        permission_mode=permission_mode,
        max_turns=args.max_turns,
        max_budget_usd=args.max_budget_usd,
        allowed_tools=allowed_tools,
        disallowed_tools=disallowed_tools,
        additional_dirs=args.add_dirs,
        custom_system_prompt=args.system_prompt,
        append_system_prompt=args.append_system_prompt,
        session_id=session_id,
    )

    # 非交互 --print 模式
    prompt = args.print if args.print is not None else args.print_prompt
    if prompt is not None:
        from ccp.entrypoints.print_mode import run_print

        return run_print(prompt, options, output_format=args.output_format)

    # daemon 模式:常驻 TCP 服务器
    if args.daemon:
        from ccp.entrypoints.daemon_mode import run_daemon_cli

        return run_daemon_cli(options, host=args.daemon_host, port=args.daemon_port)

    # 交互 REPL
    from ccp.repl.repl import run_repl

    run_repl(options)
    return 0


def _split_csv(s: str | None) -> list[str] | None:
    if not s:
        return None
    return [x.strip() for x in s.split(",") if x.strip()]


def _most_recent_session(cwd: str) -> str | None:
    from ccp.session.storage import SessionStorage

    sessions = SessionStorage.list_sessions(cwd)
    return sessions[0]["session_id"] if sessions else None


if __name__ == "__main__":
    sys.exit(main())
