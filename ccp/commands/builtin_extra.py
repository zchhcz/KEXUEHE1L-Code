"""扩展内置命令(P2)。对应原版 src/commands/* 的其余子集。

分两类(对应原版 PromptCommand / LocalCommand):
- PromptCommand:注入 prompt 由 LLM 处理(commit / review / security-review / bughunter / ...)
- LocalCommand:本地执行(diff / status / agents / mcp / memory / mode / ...)

与 builtin.py 的 13 核心命令共存,经 register_builtins 一并注册。
"""

from __future__ import annotations

import os
from typing import Any

from ccp.commands.base import Command, LocalCommand, LocalCommandResult, PromptCommand


def build_extra_commands() -> list[Command]:
    """构造扩展命令列表。对应原版 commands.ts 的扩展 import 列表。"""
    cmds: list[Command] = []

    # ── Git 工作流(PromptCommand:注入 prompt)──────────────────────────
    cmds.append(PromptCommand(
        name="commit",
        description="Create a git commit with a generated message",
        argument_hint="[message]",
        prompt=lambda args, ctx: _commit_prompt(args),
        allowedTools=["Bash(git add:*)", "Bash(git status:*)", "Bash(git commit:*)", "Bash(git diff:*)", "Bash(git log:*)"],
    ))

    cmds.append(PromptCommand(
        name="pr_comments",
        description="Get comments from a GitHub pull request",
        argument_hint="<number>",
        prompt=lambda args, ctx: f"Fetch and summarize the comments on PR #{(args or '').strip() or '<number>'}.\n"
                                  "Use `gh pr view <number> --comments` via Bash to retrieve them.",
    ))

    cmds.append(PromptCommand(
        name="issue",
        description="Get details about a GitHub issue",
        argument_hint="<number>",
        prompt=lambda args, ctx: f"Fetch and summarize GitHub issue #{(args or '').strip() or '<number>'}.\n"
                                  "Use `gh issue view <number>` via Bash.",
    ))

    # ── Review(PromptCommand)──────────────────────────────────────────
    cmds.append(PromptCommand(
        name="review",
        description="Review code changes (the pending diff on the current branch)",
        prompt=lambda args, ctx: (
            "Review the pending changes on the current branch. Run `git diff` to see the diff, "
            "then review for correctness, security, efficiency, and test coverage. "
            "Report verified findings ranked most-severe first. Apply fixes only if asked."
        ),
    ))

    cmds.append(PromptCommand(
        name="security-review",
        description="Complete a security review of the pending changes on the current branch",
        prompt=lambda args, ctx: (
            "Perform a security review of the pending changes on the current branch. "
            "Run `git diff` to see the diff, then look for: injection flaws (command/SQL/XSS), "
            "auth/authz issues, secret leakage, unsafe deserialization, path traversal, SSRF, "
            "and insecure defaults. Report verified findings with severity and remediation."
        ),
    ))

    cmds.append(PromptCommand(
        name="bughunter",
        description="Hunt for bugs in the codebase or recent changes",
        prompt=lambda args, ctx: (
            "Hunt for bugs in the codebase. Focus on the current branch's changes "
            "(run `git diff`), then expand to the surrounding code. Look for logic errors, "
            "off-by-one, null/undefined mishandling, race conditions, resource leaks, and "
            "incorrect error handling. Verify each candidate is real before reporting."
        ),
    ))

    cmds.append(PromptCommand(
        name="autofix",
        description="Automatically fix issues found in the pending changes",
        prompt=lambda args, ctx: (
            "Review the pending changes (run `git diff`), identify any obvious bugs or issues, "
            "and fix them directly with Edit. Verify the fix works (run tests if applicable). "
            "Do not make changes beyond fixing real issues."
        ),
    ))

    # ── diff(LocalCommand:展示未提交改动)──────────────────────────────
    def diff_call(args: str, context: Any) -> LocalCommandResult:
        import subprocess
        scope = (args or "").strip()
        cmd = ["git", "diff"] + (scope.split() if scope else [])
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            out = r.stdout or "(no uncommitted changes)"
            if r.stderr:
                out += f"\n<stderr>\n{r.stderr}"
            return LocalCommandResult(type="text", value=out[:20000])
        except Exception as e:
            return LocalCommandResult(type="text", value=f"Error: {e}")

    cmds.append(LocalCommand(
        name="diff", description="View uncommitted changes and per-turn diffs", call=diff_call,
    ))

    # ── branch(LocalCommand:在此点创建对话分支)────────────────────────
    def branch_call(args: str, context: Any) -> LocalCommandResult:
        from ccp.session.storage import SessionStorage
        engine = _get_engine(context)
        if engine is None:
            return LocalCommandResult(type="text", value="(no engine)")
        # 分支 = 复制当前 transcript 到新 session
        new_id = f"{engine.session_id}-branch"
        storage = SessionStorage(engine.cwd, new_id)
        storage.save(list(engine.messages))
        return LocalCommandResult(type="text", value=f"Branched conversation to session {new_id}")

    cmds.append(LocalCommand(
        name="branch", description="Create a branch of the current conversation at this point", call=branch_call,
    ))

    # ── export(LocalCommand:导出对话)──────────────────────────────────
    def export_call(args: str, context: Any) -> LocalCommandResult:
        engine = _get_engine(context)
        if engine is None:
            return LocalCommandResult(type="text", value="(no engine)")
        lines = []
        for m in engine.messages:
            role = m.role()
            content = m.api_content()
            if isinstance(content, list):
                text = " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
            else:
                text = str(content or "")
            if text.strip():
                lines.append(f"## {role}\n{text}\n")
        out = "\n".join(lines) or "(empty conversation)"
        target = (args or "").strip()
        if target:
            try:
                with open(target, "w", encoding="utf-8") as f:
                    f.write(out)
                return LocalCommandResult(type="text", value=f"Exported conversation to {target}")
            except Exception as e:
                return LocalCommandResult(type="text", value=f"Export error: {e}")
        return LocalCommandResult(type="text", value=out[:20000])

    cmds.append(LocalCommand(
        name="export", description="Export the current conversation to a file or stdout",
        call=export_call, argument_hint="[file]",
    ))

    # ── summary / recap(PromptCommand:生成摘要)────────────────────────
    cmds.append(PromptCommand(
        name="summary",
        description="Generate and display a session summary",
        prompt="Summarize the current session: what was requested, what was done, key decisions, and any open items. Present it concisely.",
    ))

    cmds.append(PromptCommand(
        name="recap",
        description="Generate a one-line session recap now",
        prompt="Give a one-line recap of the current session so far.",
    ))

    # ── workflows / teleport / goal(LocalCommand)─────────────────
    cmds.append(LocalCommand(
        name="workflows",
        description="View live workflow progress (monitoring panel)",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_workflows_panel(args)),
    ))

    cmds.append(LocalCommand(
        name="teleport",
        description="Resume a KEXUEHE1LCode session from claude.ai",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_not_available("/teleport", "Session teleport from claude.ai")),
    ))

    cmds.append(LocalCommand(
        name="goal",
        description="Drive toward an objective across turns",
        argument_hint="[<objective> | status | clear | pause | resume | continue | complete]",
        call=lambda args, ctx: _goal_command(args, ctx),
    ))

    # ── agents / attach / skills / mcp / memory(LocalCommand)──────────
    cmds.append(LocalCommand(
        name="agents",
        description="Manage agent configurations",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_list_agents()),
    ))

    cmds.append(LocalCommand(
        name="attach",
        description="Attach to a sub Claude CLI instance via named pipe",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_not_available("/attach", "Pipe IPC attach")),
    ))

    cmds.append(LocalCommand(
        name="skills",
        description="List and manage available skills",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_list_skills(ctx)),
    ))

    cmds.append(LocalCommand(
        name="mcp",
        description="Manage MCP servers",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_not_available("/mcp", "MCP client management")),
    ))

    cmds.append(LocalCommand(
        name="memory",
        description="Edit Claude memory files",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_edit_memory(args)),
        argument_hint="[file]",
    ))

    # ── mode / effort / fast / output-style(LocalCommand)──────────────
    def mode_call(args: str, context: Any) -> LocalCommandResult:
        engine = _get_engine(context)
        valid = ("default", "acceptEdits", "plan", "bypassPermissions")
        if not (args or "").strip():
            cur = getattr(engine.options, "permission_mode", "default") if engine else "default"
            return LocalCommandResult(type="text", value=f"Current permission mode: {cur}\nAvailable: {', '.join(valid)}")
        new = args.strip()
        if new not in valid:
            return LocalCommandResult(type="text", value=f"Invalid mode. Available: {', '.join(valid)}")
        if engine:
            engine.options.permission_mode = new
        return LocalCommandResult(type="text", value=f"Permission mode set to {new}")

    cmds.append(LocalCommand(
        name="mode", description="Show or set the permission mode",
        call=mode_call, argument_hint="[default|acceptEdits|plan|bypassPermissions]",
    ))

    def effort_call(args: str, context: Any) -> LocalCommandResult:
        levels = ("low", "medium", "high", "xhigh", "max")
        if not (args or "").strip():
            cur = os.environ.get("KEXUEHE1L_EFFORT", "medium")
            return LocalCommandResult(type="text", value=f"Current effort: {cur}\nAvailable: {', '.join(levels)}")
        new = args.strip()
        if new not in levels:
            return LocalCommandResult(type="text", value=f"Invalid effort. Available: {', '.join(levels)}")
        os.environ["KEXUEHE1L_EFFORT"] = new
        return LocalCommandResult(type="text", value=f"Effort set to {new}")

    cmds.append(LocalCommand(
        name="effort", description="Set effort level for model usage",
        call=effort_call, argument_hint="[low|medium|high|xhigh|max]",
    ))

    cmds.append(LocalCommand(
        name="fast",
        description="Toggle fast mode (faster Opus output)",
        call=lambda args, ctx: _toggle_env("KEXUEHE1L_FAST_MODE", "Fast mode", args),
    ))

    cmds.append(LocalCommand(
        name="output-style",
        description="Set the output style (deprecated: use /config)",
        call=lambda args, ctx: LocalCommandResult(type="text", value="Use /config to change output style."),
    ))

    cmds.append(LocalCommand(
        name="poor",
        description="Toggle Poor Mode (disable memory extraction and typing suggestions)",
        call=lambda args, ctx: _toggle_env("KEXUEHE1L_POOR_MODE", "Poor mode", args),
        argument_hint="[on|off]",
    ))

    # ── vim / voice / thinkback / rewind(LocalCommand 占位)─────────────
    cmds.append(LocalCommand(
        name="vim", description="Toggle between Vim and Normal editing modes",
        call=lambda args, ctx: _toggle_env("KEXUEHE1L_VIM_MODE", "Vim mode", args),
    ))

    cmds.append(LocalCommand(
        name="voice", description="Toggle voice mode (speech input via ASR)",
        call=lambda args, ctx: _voice_command(args),
        argument_hint="[on|off]",
    ))

    cmds.append(LocalCommand(
        name="thinkback", description="Your KEXUEHE1LCode year in review",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_not_available("/thinkback", "Year-in-review")),
    ))

    cmds.append(LocalCommand(
        name="rewind", description="Rewind to an earlier point in the conversation",
        call=lambda args, ctx: LocalCommandResult(type="text", value=_not_available("/rewind", "Conversation rewind")),
    ))

    # ── misc PromptCommand ─────────────────────────────────────────────
    cmds.append(PromptCommand(
        name="feedback",
        description="Submit feedback about KEXUEHE1LCode",
        prompt="The user wants to give feedback. Acknowledge and note that feedback is logged locally.",
    ))

    cmds.append(PromptCommand(
        name="perf-issue",
        description="Investigate a performance issue in the codebase",
        prompt="Investigate performance: profile or read the relevant code paths, identify bottlenecks, and propose concrete optimizations with expected impact.",
    ))

    cmds.append(PromptCommand(
        name="explore",
        description="Explore the codebase structure",
        prompt="Explore the codebase: map the main directories, entry points, and architecture. Present a concise structural overview with file references.",
    ))

    cmds.append(PromptCommand(
        name="explain-code",
        description="Explain the selected code or topic in detail",
        prompt=lambda args, ctx: f"Explain the following in detail:\n\n{args}" if args else "Explain the current codebase structure.",
    ))

    cmds.append(PromptCommand(
        name="init-verifiers",
        description="Set up verification (tests/lint) for the project",
        prompt="Set up verification for this project: detect the test/lint setup, and if missing or incomplete, propose a minimal verification harness. Do not break existing config.",
    ))

    # ── login/logout 补充(builtin 已有 login,此处加 logout)──────────
    async def logout_call(args: str, context: Any) -> LocalCommandResult:
        from ccp.config.auth import LoginConfig, save_login_config
        try:
            save_login_config(LoginConfig())
            return LocalCommandResult(type="text", value="[logged out]")
        except Exception as e:
            return LocalCommandResult(type="text", value=f"Logout error: {e}")

    cmds.append(LocalCommand(
        name="logout", description="Log out and clear stored API credentials", call=logout_call,
    ))

    # ── ultracode(P5:进入多 agent workflow 编排模式)──────────────────
    cmds.append(PromptCommand(
        name="ultracode",
        description="Enter multi-agent workflow orchestration mode",
        prompt=lambda args, ctx: _ultracode_prompt(args),
        is_hidden=False,
    ))

    # ── dream(P5:记忆整合 pass)──────────────────────────────────
    cmds.append(PromptCommand(
        name="dream",
        description="Reorganize and consolidate memory files (memory dream)",
        prompt=lambda args, ctx: _dream_prompt(ctx),
    ))

    # ── 命名工作流(.claude/workflows/<name>.py -> /<name>)──────────
    cmds.extend(_named_workflow_commands())

    return cmds


# ============================================================================
# 辅助
# ============================================================================
def _get_engine(context: Any):
    if context is None:
        return None
    return getattr(context, "engine", None) or (context if hasattr(context, "model") else None)


def _not_available(cmd: str, feature: str) -> str:
    return f"{cmd}: {feature} is not available in this build (planned for a later phase)."


def _workflows_panel(args: str) -> str:
    """/workflows:渲染运行面板。对应原版 /workflows Ink 面板(纯文本简化版)。"""
    try:
        from ccp.services.workflow.service import get_workflow_service

        svc = get_workflow_service()
        active_only = (args or "").strip().lower() not in ("all", "-a", "--all")
        return svc.render_panel(active_only=active_only)
    except Exception as e:
        return f"Error loading workflows panel: {e}"


def _goal_command(args: str, context: Any) -> LocalCommandResult:
    """/goal:目标持续驱动。对应原版 src/commands/goal/。
    子命令:status|clear|pause|resume|continue|complete|<objective>。"""
    from ccp.services.goal import (
        clear_goal,
        complete_goal,
        continue_goal_from_max_turns,
        get_goal,
        pause_goal,
        persist_current_goal,
        persist_goal_clear,
        resume_goal,
        set_goal,
    )
    from ccp.services.goal.state import (
        MAX_OBJECTIVE_CHARS,
        format_goal_status,
        increment_goal_turns,
        truncate_for_display,
    )

    engine = _get_engine(context)
    session_id = getattr(engine, "session_id", None) if engine else None
    transcript = getattr(engine, "storage", None)
    transcript_path = str(transcript.path) if transcript and hasattr(transcript, "path") else None

    arg = (args or "").strip()
    key = arg.lower() if arg else ""

    if not arg or key == "status":
        g = get_goal(session_id)
        if g is None:
            return LocalCommandResult(type="text", value="No active goal. Set one with `/goal <objective>`.")
        return LocalCommandResult(type="text", value=format_goal_status(g))

    if key == "clear":
        had = clear_goal(session_id)
        if had:
            persist_goal_clear(session_id, transcript_path)
            return LocalCommandResult(type="text", value="Goal cleared.")
        return LocalCommandResult(type="text", value="No active goal to clear.")

    if key == "pause":
        g = pause_goal(session_id)
        if g:
            persist_current_goal(session_id, transcript_path)
            return LocalCommandResult(type="text", value="Goal paused.")
        return LocalCommandResult(type="text", value="No active goal to pause.")

    if key == "resume":
        g = get_goal(session_id)
        if g and g.status == "max_turns":
            return LocalCommandResult(type="text", value="Goal is in max-turns state. Use `/goal continue` to reset and continue.")
        g = resume_goal(session_id)
        if g:
            persist_current_goal(session_id, transcript_path)
            res = LocalCommandResult(type="text", value="Goal resumed.")
            res.should_goal_query = True
            return res
        return LocalCommandResult(type="text", value="No paused goal to resume.")

    if key == "continue":
        g = continue_goal_from_max_turns(session_id)
        if g:
            persist_current_goal(session_id, transcript_path)
            res = LocalCommandResult(type="text", value=f"Goal continuation counter reset (0/150). Continuing...")
            res.should_goal_query = True
            return res
        return LocalCommandResult(type="text", value="Current goal is not in max-turns state.")

    if key == "complete":
        g = complete_goal(session_id)
        if g:
            persist_current_goal(session_id, transcript_path)
            return LocalCommandResult(type="text", value="Goal marked complete.")
        return LocalCommandResult(type="text", value="No active goal to complete.")

    # 新 objective
    if len(arg) > MAX_OBJECTIVE_CHARS:
        return LocalCommandResult(type="text", value=f"Objective too long (max {MAX_OBJECTIVE_CHARS} chars).")
    existing = get_goal(session_id)
    if existing and existing.status != "complete":
        # 已有未完成目标:需确认替换(端口简化为直接替换并提示)
        prev = existing.objective
        set_goal(arg, session_id=session_id)
        increment_goal_turns(session_id)
        persist_current_goal(session_id, transcript_path)
        res = LocalCommandResult(type="text", value=f"Goal replaced (was: {truncate_for_display(prev)}).\nGoal set: {truncate_for_display(arg)}")
        res.should_goal_query = True
        return res
    set_goal(arg, session_id=session_id)
    increment_goal_turns(session_id)
    persist_current_goal(session_id, transcript_path)
    res = LocalCommandResult(type="text", value=f"Goal set: {truncate_for_display(arg)}")
    res.should_goal_query = True
    return res


def _ultracode_prompt(args: str) -> str:
    """/ultracode:注入多 agent workflow 编排手册。对应原版 src/skills/bundled/ultracode.ts。"""
    base = (
        "You are now in multi-agent workflow orchestration mode (ultracode). For substantive "
        "tasks, author and run a workflow by default - the goal is the most exhaustive, correct "
        "answer you can produce. The Workflow tool runs a deterministic Python script that "
        "orchestrates subagents via the injected primitives: agent(), parallel(), pipeline(), "
        "phase(), log(), workflow(), args, budget.\n\n"
        "When to use a workflow: the task can be decomposed or parallelized, needs multi-"
        "perspective confidence (independent perspectives + adversarial verify before "
        "committing), or exceeds a single context (migrations, audits, broad sweeps).\n\n"
        "Script rules: Python; module-level `meta = {...}` dict literal; `async def main():` "
        "returning the result; primitives are injected globals; no import; no non-deterministic "
        "calls (time.time/random.*/datetime.now()/uuid4). Default maxConcurrency=3 (hard ceiling "
        "16); omit to use 3, ask via AskUserQuestion to set higher.\n\n"
        "Patterns: pipeline (no barrier) is the default - each item flows through stages "
        "independently. parallel (barrier) only when stage N needs ALL of stage N-1. Adversarial "
        "verify: spawn skeptics to refute findings, kill if majority refute. Judge panel: "
        "generate N independent attempts, score, synthesize. Loop-until-dry: keep spawning "
        "finders until K consecutive rounds return nothing new. Same script + args + call order "
        "-> 100% journal hit on resume (resumeFromRunId).\n\n"
        "For multi-phase work, run several workflows in sequence - read each result before "
        "deciding the next phase. You stay in the loop. Lean toward orchestrating and "
        "adversarially verifying unless the work is trivial."
    )
    if (args or "").strip():
        base += f"\n\n## User input\n\n{args.strip()}"
    return base


def _named_workflow_commands() -> list[Command]:
    """扫描 .claude/workflows/*.py,为每个生成 /<name> 命令(prompt 型)。
    对应原版 namedWorkflowCommands.ts。"""
    out: list[Command] = []
    try:
        from ccp.services.workflow.registry import get_prompt_for_named_command, list_named_workflows

        cwd = os.getcwd()
        for name in list_named_workflows(cwd):
            out.append(PromptCommand(
                name=name,
                description=f'Run the "{name}" workflow',
                prompt=(lambda n: (lambda a, ctx: get_prompt_for_named_command(n, a)))(name),
            ))
    except Exception:
        pass
    return out


def _dream_prompt(ctx: Any) -> str:
    """/dream:盖整合锁 + 注入记忆整合提示词(主循环跑,全工具)。
    对应原版 /dream skill + autoDream consolidationPrompt。"""
    from ccp.services.auto_dream import build_dream_command_prompt

    engine = _get_engine(ctx)
    cwd = getattr(engine, "cwd", None) if engine else os.getcwd()
    try:
        return build_dream_command_prompt(cwd)
    except Exception as e:
        return f"Error building dream prompt: {e}"


def _voice_command(args: str) -> LocalCommandResult:
    """/voice:切换语音输入模式。对应原版 /voice。"""
    from ccp.services.voice import is_asr_configured, is_voice_mode_enabled, set_voice_mode

    a = (args or "").strip().lower()
    if a in ("on", "1", "true", "yes"):
        set_voice_mode(True)
    elif a in ("off", "0", "false", "no"):
        set_voice_mode(False)
    else:
        # toggle
        set_voice_mode(not is_voice_mode_enabled())
    state = "on" if is_voice_mode_enabled() else "off"
    note = ""
    if is_voice_mode_enabled() and not is_asr_configured():
        note = "\n[yellow]ASR not configured (set DOUBAO_ASR_APP_ID + DOUBAO_ASR_ACCESS_TOKEN).[/yellow]"
    if is_voice_mode_enabled() and note == "":
        note = "\n[dim]Voice mode on: use the voice capture to dictate input.[/dim]"
    return LocalCommandResult(type="text", value=f"Voice mode: {state}.{note}")


def _toggle_env(var: str, label: str, args: str) -> LocalCommandResult:
    cur = os.environ.get(var, "").lower() in ("1", "true", "yes", "on")
    if (args or "").strip().lower() in ("on", "1", "true", "yes"):
        os.environ[var] = "1"
        return LocalCommandResult(type="text", value=f"{label} enabled.")
    if (args or "").strip().lower() in ("off", "0", "false", "no"):
        os.environ[var] = "0"
        return LocalCommandResult(type="text", value=f"{label} disabled.")
    # toggle
    os.environ[var] = "0" if cur else "1"
    return LocalCommandResult(type="text", value=f"{label} {'disabled' if cur else 'enabled'}.")


def _commit_prompt(args: str) -> str:
    msg = (args or "").strip()
    extra = f"\nUse this message (but still follow the protocol):\n> {msg}" if msg else ""
    return (
        "## Context\n"
        "- Current git status: !`git status`\n"
        "- Current git diff (staged and unstaged changes): !`git diff HEAD`\n"
        "- Current branch: !`git branch --show-current`\n"
        "- Recent commits: !`git log --oneline -10`\n\n"
        "## Git Safety Protocol\n"
        "- NEVER update the git config\n"
        "- NEVER skip hooks (--no-verify, etc.) unless the user explicitly requests it\n"
        "- CRITICAL: ALWAYS create NEW commits. NEVER use git commit --amend unless explicitly requested\n"
        "- Do not commit files that likely contain secrets (.env, credentials.json, etc)\n"
        "- If there are no changes to commit, do not create an empty commit\n"
        "- Never use git commands with the -i flag\n\n"
        "## Your task\n"
        "Based on the above changes, create a single git commit:\n"
        "1. Analyze the staged changes and draft a concise commit message following this repo's style\n"
        "2. Stage relevant files and create the commit using HEREDOC syntax:\n"
        "```\n"
        "git commit -m \"$(cat <<'EOF'\nCommit message here.\nEOF\n"
        ")\"\n"
        "```\n"
        "Stage and create the commit in a single message. Do not use any other tools or send other text." + extra
    )


def _list_agents() -> str:
    """列出已注册的 agent 类型。对应原版 /agents 列表。"""
    from ccp.constants.prompts import DEFAULT_AGENT_PROMPT

    return (
        "Available agent types:\n"
        "  - general-purpose (default): a capable general agent\n\n"
        f"Default agent prompt:\n{DEFAULT_AGENT_PROMPT}\n\n"
        "Custom agents: place Markdown files in .claude/agents/ (frontmatter: name, description, model, tools)."
    )


def _list_skills(ctx: Any) -> str:
    """列出可用 skill。"""
    try:
        from ccp.skills import list_skills, load_all_skills
        cwd = os.getcwd()
        skills = load_all_skills(cwd)
        if not skills:
            return "No skills available."
        lines = ["Available skills:", ""]
        for s in skills:
            hint = f" {s.argument_hint}" if s.argument_hint else ""
            lines.append(f"  /{s.name}{hint} [{s.source}] - {s.description}")
        return "\n".join(lines)
    except Exception as e:
        return f"Error listing skills: {e}"


def _edit_memory(args: str) -> str:
    """打开/创建记忆文件(项目级 memdir)。对应原版 /memory。"""
    from ccp.services.memdir.paths import get_auto_mem_path, get_auto_mem_entrypoint

    cwd = os.getcwd()
    mem_dir = get_auto_mem_path(cwd)
    os.makedirs(mem_dir, exist_ok=True)
    if not (args or "").strip():
        files = [f for f in os.listdir(mem_dir) if f.endswith(".md")] if os.path.isdir(mem_dir) else []
        return (
            f"Memory dir: {mem_dir}\n"
            f"Index: {get_auto_mem_entrypoint(cwd)}\n"
            f"Files: {', '.join(files) or '(none)'}\nUse /memory <file> to open one."
        )
    name = args.strip()
    if not name.endswith(".md"):
        name += ".md"
    path = os.path.join(mem_dir, name)
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# {name[:-3]}\n\n")
    return f"Memory file ready: {path}\n(Open and edit it directly.)"
