"""Workflow 工具。对应原版 packages/builtin-tools/src/tools/WorkflowTool/ + tool/schema.ts。

模型写一段 Python 脚本(script/name/scriptPath)+ args,工具后台启动 run_workflow,
立即返回 run_id。进度经 /workflows 查看,完成时发任务通知。

并发规则(忠实原版):默认 maxConcurrency=3,硬上限 16。设非 3 值前须先 AskUserQuestion
(本端口不强制模型行为,由 prompt 约束)。
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import WORKFLOW_TOOL_NAME
from ccp.services.workflow.constants import (
    DEFAULT_MAX_CONCURRENCY,
    MAX_CONCURRENCY,
    WORKFLOW_MAX_RESULT_CHARS,
)
from ccp.services.workflow.engine import WorkflowHost, format_value
from ccp.services.workflow.journal import JournalStore
from ccp.services.workflow.registry import resolve_named_workflow
from ccp.services.workflow.script import parse_script, sanitize_workflow_name
from ccp.services.workflow.service import get_workflow_service
from ccp.services.workflow.types import (
    AgentRunResult,
    ScriptError,
    WorkflowError,
)


class WorkflowInput(BaseModel):
    script: str | None = Field(None, description="Self-contained workflow script. Must begin with `export const meta = {...}` (Python: a `meta = {...}` dict literal) and define `async def main():` returning the result. Pass args as a real JSON value, not stringified.")
    name: str | None = Field(None, description="Name of a saved workflow under .claude/workflows/<name>.py")
    scriptPath: str | None = Field(None, description="Absolute path to a workflow script, must be within cwd after resolve.")
    args: Any = Field(None, description="Any JSON value (object/array/string/number/boolean/null) passed to the script as the global `args`.")
    resumeFromRunId: str | None = Field(None, description="Resume a prior run: replay the journal (cached agent calls return instantly), then run live from the divergence point.")
    description: str | None = Field(None, description="A short (3-5 word) summary of what this workflow does.")
    title: str | None = Field(None, description="Title shown in the progress viewer.")
    maxConcurrency: int | None = Field(None, description=f"Max concurrent agents (default {DEFAULT_MAX_CONCURRENCY}, hard ceiling {MAX_CONCURRENCY}). OMIT to use {DEFAULT_MAX_CONCURRENCY}. To set any value other than {DEFAULT_MAX_CONCURRENCY}, first ask the user via AskUserQuestion.")


_WORKFLOW_PROMPT = """\
Execute a workflow script that orchestrates multiple subagents to complete a task.

ONLY call this tool when the user has explicitly opted into multi-agent orchestration: \
they included the keyword "ultracode", asked you to "use a workflow" / "fan out agents" / \
"orchestrate with subagents", invoked a skill or command whose instructions tell you to, \
or asked to run a specific named/saved workflow. For any other task - even one that would \
benefit from parallelism - do NOT call this; use the Agent tool, or briefly describe what a \
multi-agent workflow could do and ask whether to run one.

Provide the script inline via `script`, or named via `name` (under .claude/workflows/), or \
by absolute path via `scriptPath`. Pass `args` as a real JSON value (object/array/etc.), \
not a stringified JSON string. `resumeFromRunId` replays the journal - cached agent() calls \
return instantly, then the script runs live from the divergence point.

## Script execution model (Python)

Scripts are Python (not JS/TS). The engine injects these globals: `agent`, `parallel`, \
`pipeline`, `phase`, `log`, `workflow`, `args`, `budget`. Your script must:

1. Define a module-level `meta = {"name": ..., "description": ..., "phases": [...]}` dict \
   literal (pure literals only - no variable references inside).
2. Define `async def main():` and `return` the workflow result. The engine `await`s it.
3. Use the injected primitives inside main() (they are in scope as globals).

`import` is forbidden. Non-deterministic calls are forbidden (`time.time`, `random.*`, \
`datetime.now()`, `uuid.uuid4`) - they break resume determinism. Pass timestamps/seeds via \
`args`; vary work by index. Same script + same args + same call order -> 100% journal hit \
on resume.

## Primitives

- `agent(prompt, opts?) -> Any`: spawn a subagent. Returns its output (string, or dict if \
  `opts.schema` given). Dead/skipped agents return None - filter with `.filter(None)` (note: \
  `.filter(Boolean)` is JS; in Python use a list comprehension). `opts`: {label, phase, \
  schema (JSON Schema -> agent returns validated dict), model, effort, agentType, \
  isolation: 'worktree' (runs agent in an isolated git worktree; fail-closed on creation \
  failure - the agent dies, no fallback to shared cwd; cleanup runs in finally, worktrees \
  with changes are retained)}.
- `parallel(thunks) -> list`: BARRIER. Awaits all thunks (each `() -> awaitable`). Use when \
  you genuinely need ALL results together. Per-item errors -> None.
- `pipeline(items, *stages) -> list`: NO barrier. Each item runs stages in sequence, items \
  run concurrently. Stage callback `(prev, item, index)`; stage 1 gets `prev = item`. A stage \
  throwing drops that item to None. DEFAULT for multi-stage work.
- `phase(title)`: start a named progress group.
- `log(message)`: emit a narrator progress line.
- `workflow(ref, args?)`: run a sub-workflow (shares resources, one nesting level).
- `args`: the JSON value you passed in.
- `budget`: `{total, spent(), remaining()}` shared token pool (null total = unlimited).

## Concurrency

Default maxConcurrency = 3, hard ceiling 16. OMIT the field to use 3. To set any value other \
than 3, first ask the user via AskUserQuestion (propose 3/6/9 with 3 marked Recommended). \
Never silently raise above 3.

## When to use which pattern

- Decompose/cover in parallel -> pipeline of finders.
- Confidence -> independent perspectives + adversarial verify before committing.
- Scale beyond one context -> migrate/audit/broad sweep.
- Default to pipeline (no barrier); reach for parallel only when stage N needs ALL of stage N-1.

Returns immediately with a run_id; you are notified on completion. Use /workflows to view \
live progress. See /ultracode for the full playbook.
"""


class WorkflowTool(Tool):
    name = WORKFLOW_TOOL_NAME
    input_schema = WorkflowInput
    max_result_size_chars = WORKFLOW_MAX_RESULT_CHARS
    should_defer = True  # deferred(经 SearchExtraTools 发现),避免常驻 schema

    async def description(self, input_: dict, options: dict) -> str:
        return "Execute a workflow script that orchestrates multiple subagents to complete a task"

    async def prompt(self) -> str:
        return _WORKFLOW_PROMPT

    def is_enabled(self) -> bool:
        # 对应原版 feature('WORKFLOW_SCRIPTS') 编译期门控,本端口默认开
        return os.environ.get("CCP_DISABLE_WORKFLOW", "").lower() not in ("1", "true", "yes")

    def is_read_only(self, input_: dict) -> bool:
        return False

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        input_ = input_ or {}
        has_source = any(input_.get(k) for k in ("script", "name", "scriptPath"))
        if not has_source and not input_.get("resumeFromRunId"):
            return ValidationResult.fail("One of script, name, or scriptPath must be provided")
        mc = input_.get("maxConcurrency")
        if mc is not None:
            if not isinstance(mc, int) or mc < 1 or mc > MAX_CONCURRENCY:
                return ValidationResult.fail(
                    f"maxConcurrency must be an int in [1, {MAX_CONCURRENCY}]"
                )
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        args = args or {}
        cwd = getattr(context, "cwd", None) or os.getcwd()

        # 1. 解析脚本来源
        try:
            source, workflow_file = _resolve_script_source(args, cwd)
        except (ScriptError, WorkflowError) as e:
            return ToolResult(data=f"Error: {e}")
        except Exception as e:
            return ToolResult(data=f"Error: {e}")

        # 2. 快速校验(parse_script)
        try:
            parse_script(source)
        except (ScriptError, WorkflowError) as e:
            return ToolResult(data=f"Error: script validation failed: {e}")

        # 3. 构 host(run_agent 用 context.agent_runner = spawn_subagent)
        runner = getattr(context, "agent_runner", None)
        if runner is None:
            return ToolResult(data="Error: agent runner not available in this context (cannot spawn workflow subagents)")

        host = WorkflowHost(
            run_agent=_make_run_agent(runner, context),
            cwd=cwd,
            runs_dir=str(Path(cwd) / ".claude" / "workflow-runs"),
            resolve_sub_workflow=_make_sub_workflow_resolver(cwd),
        )

        # 4. 启动后台运行
        service = get_workflow_service()
        # Q1 修复:原 `if on_progress is not None or True:` 的 or True 使条件恒真,
        # on_progress is not None 沦为永不短路的死代码,误导维护者以为 on_progress 可能
        # 非 None 而去排查「何时非 None」。configure 本就应无条件执行(幂等:start_run
        # 内 _runs_dir 为空时也会再配一次,但此处须先调以记录 on_notification,否则
        # start_run 的内部 configure 用旧值 self._on_notification 丢失通知回调),故删去恒真条件。
        notif = getattr(context, "add_notification", None)
        service.configure(cwd=cwd, on_notification=notif)

        workflow_name = args.get("name") or args.get("title") or "workflow"
        resume_from = args.get("resumeFromRunId")
        # P5-19 修复:resume 时比对脚本与 journal 持久化的旧脚本,变更则 script_changed=True。
        # 原硬编码 False,改脚本后 resume 仍加载旧 journal key(叠加 P5-5 已修的截断,行为
        # 不致崩溃,但 stale key 先碰后 live,多轮 resume 后 journal 膨胀)。engine.py:352-355
        # 读 opts.script_changed 决定是否 truncate journal。P5-19 已实现 worktree
        # isolation:_make_run_agent 读 opts.isolation,worktree 创建/清理见该函数。
        script_changed = False
        runs_dir = str(Path(cwd) / ".claude" / "workflow-runs")
        if resume_from:
            try:
                sp = JournalStore(runs_dir).script_path(resume_from)
                if sp.exists():
                    script_changed = sp.read_text(encoding="utf-8") != source
            except Exception:
                pass
        try:
            run_id, _cancel = await service.start_run(
                host=host,
                script=source,
                args=_normalize_args(args.get("args")),
                workflow_name=workflow_name,
                resume_from_run_id=resume_from,
                max_concurrency=args.get("maxConcurrency"),
                script_changed=script_changed,
                on_progress=on_progress,  # Q1 修复:透传调用方回调(当前 orchestration:210 传 None),打通工具->服务级 progress 链路,不再硬编码 None 丢弃任何未来回调
            )
        except Exception as e:
            return ToolResult(data=f"Error: failed to start workflow: {e}")

        # 5. 持久化内联脚本(失败降级,不中止)
        if workflow_file is None and args.get("script"):
            try:
                js = JournalStore(service.runs_dir)
                js.persist_script(run_id, source)
                workflow_file = str(js.script_path(run_id))
            except Exception:
                pass

        # 6. 立即返回
        where = workflow_file or f"<inline run {run_id}>"
        msg = (
            "Workflow started (running in the background).\n"
            f"run_id: {run_id}\n"
            f"workflow: {workflow_name}\n"
            f"script: {where}\n\n"
            "You will be notified on completion. Use /workflows to view live progress."
        )
        return ToolResult(data=msg)


# ============================================================================
# 脚本来源解析(对应原版 resolveScriptSource)
# ============================================================================
def _resolve_script_source(args: dict, cwd: str) -> tuple[str, str | None]:
    """返回 (source, workflow_file|None)。"""
    if args.get("script"):
        return args["script"], None
    if args.get("scriptPath"):
        sp = args["scriptPath"]
        resolved = Path(sp).resolve()
        cwd_resolved = Path(cwd).resolve()
        try:
            resolved.relative_to(cwd_resolved)
        except ValueError:
            raise ScriptError(f'scriptPath "{sp}" is out of bounds (must be within {cwd})')
        if not resolved.exists():
            raise ScriptError(f'scriptPath "{sp}" does not exist')
        return resolved.read_text(encoding="utf-8"), str(resolved)
    if args.get("name"):
        name = sanitize_workflow_name(args["name"])
        found = resolve_named_workflow(cwd, name)
        if found is None:
            raise ScriptError(f'Named workflow "{name}" not found in .claude/workflows/')
        source, path = found
        return source, str(path)
    raise ScriptError("One of script, name, or scriptPath must be provided")


def _normalize_args(raw: Any) -> Any:
    """对应原版 normalizeArgs:字符串尝试 JSON.parse,失败回退原字符串。"""
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, (dict, list)):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
        return raw
    return raw


# ============================================================================
# host.run_agent:用 spawn_subagent 跑子 agent
# ============================================================================
def _make_run_agent(runner, context: ToolUseContext):
    """构造 run_agent(prompt, opts, cancel_event, on_progress) -> AgentRunResult。"""

    async def run_agent(
        prompt: str,
        opts: dict,
        cancel_event: asyncio.Event | None,
        on_progress=None,
    ) -> AgentRunResult:
        schema = opts.get("schema")
        model = opts.get("model")
        agent_type = opts.get("agentType")
        full_prompt = prompt
        if schema is not None:
            full_prompt = (
                prompt
                + "\n\nYour final output MUST be a single JSON object matching this schema "
                f"(return ONLY the JSON, no prose, no markdown fences):\n{json.dumps(schema, ensure_ascii=False)}"
            )
        # P5-19 实现:isolation:'worktree' -- 子 agent 跑在独立 git worktree
        # (对应原版 claudeCodeBackend.ts:221 createAgentWorktree)。并发 agent 各自独立
        # worktree 不冲突;创建失败 fail-closed(不 fallback 共享 cwd,避免并发写竞争)。
        worktree_path: str | None = None
        if opts.get("isolation") == "worktree":
            try:
                worktree_path = await _create_agent_worktree(context)
            except Exception as e:
                return AgentRunResult(kind="dead", reason="worktree-failed", detail=str(e))
        # 检查取消
        if cancel_event is not None and cancel_event.is_set():
            if worktree_path is not None:
                await _cleanup_agent_worktree(worktree_path)
            return AgentRunResult(kind="dead", reason="aborted")
        try:
            report = await runner(
                prompt=full_prompt,
                subagent_type=agent_type,
                model=model,
                run_in_background=False,
                parent_context=context,
                on_progress=on_progress,
                cwd=worktree_path,
            )
        except asyncio.CancelledError:
            # P5-16 修复:Py3.11+ CancelledError 属 BaseException,吞掉不 re-raise
            # 会使取消不传播(kill 失效)。记录后重新抛出。
            raise
        except Exception as e:
            if worktree_path is not None:
                await _cleanup_agent_worktree(worktree_path)
            return AgentRunResult(kind="dead", reason="runagent-threw", detail=str(e))
        finally:
            # 清理 worktree(无论 ok/dead)。有改动保留并记 detail,无改动删除。
            if worktree_path is not None:
                await _cleanup_agent_worktree(worktree_path)

        if report is None:
            return AgentRunResult(kind="dead", reason="no-output", detail="subagent produced no output")

        output: Any = str(report)
        tool_count = 0
        # P5-14 修复:从子 agent report 提取 usage 填 AgentRunResult。report 是
        # spawn_subagent 返回的 _SubagentReport(str 子类),携带 .usage(token 统计)。
        # engine agent() 取 usage.get('output_tokens') 充 budget;此前不填致恒 0、
        # budget 永不计费。getattr 兜底:纯 str report(非 _SubagentReport)返回 {}。
        usage = getattr(report, "usage", None) or {}
        if schema is not None:
            parsed = _extract_structured_output(str(report))
            if parsed is None:
                return AgentRunResult(kind="dead", reason="no-structured-output", detail="subagent did not return valid JSON")
            output = parsed
        return AgentRunResult(kind="ok", output=output, model=model, tool_count=tool_count, usage=usage)

    return run_agent


# ============================================================================
# Workflow isolation worktree(对应原版 createAgentWorktree/cleanupWorkflowWorktree)
# 轻量实现:复用 worktree.py 的 _git_common_root + git worktree add/remove,不复用
# EnterWorktreeTool 的全局 _WORKTREE_STATE(那个是会话级单 worktree,workflow 需并发多 worktree)。
# ============================================================================
_workflow_agent_seq = 0


async def _create_agent_worktree(context: ToolUseContext) -> str:
    """创建 workflow agent 专用 git worktree,返回 worktree 路径。

    对应原版 createAgentWorktree(slug):在主仓库 .claude/worktrees/ 下建新分支 worktree。
    失败抛异常(fail-closed)。slug 用进程内递增 seq 保证并发唯一。
    """
    import uuid

    from ccp.tools.worktree import _git_common_root

    cwd = getattr(context, "cwd", None) or os.getcwd()
    root = _git_common_root(cwd)
    if root is None:
        raise RuntimeError(
            "Cannot create agent worktree: not in a git repository and no "
            "WorktreeCreate hooks configured."
        )
    global _workflow_agent_seq
    _workflow_agent_seq += 1
    slug = f"wf-{uuid.uuid4().hex[:8]}-{_workflow_agent_seq}"
    wt_path = os.path.join(root, ".claude", "worktrees", slug)
    branch = f"cc-wf-{slug}"
    os.makedirs(os.path.dirname(wt_path), exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        "git", "worktree", "add", "-b", branch, wt_path, "HEAD",
        cwd=root,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_b, stderr_b = await proc.communicate()
    if proc.returncode != 0:
        err = stderr_b.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git worktree add failed for {slug}: {err}")
    return wt_path


async def _cleanup_agent_worktree(wt_path: str) -> None:
    """清理 workflow agent worktree。有改动保留并记日志,无改动删除。

    对应原版 cleanupWorkflowWorktree:hasWorktreeChanges 判改动,有改动保留(不删),
    无改动 git worktree remove + branch -D。

    注意:git worktree remove 须在主仓库(或任一其他 worktree)执行,不能在被删的
    worktree 内自删(git 拒绝)。从 wt_path 用 --git-common-dir 定位主仓库根。
    """
    import subprocess

    # 判断 worktree 是否存在(可能已被外部删)
    if not os.path.isdir(wt_path):
        return
    # 定位主仓库根(--git-common-dir 指向主仓库 .git,父目录即根)
    main_root = wt_path
    try:
        cd = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"], cwd=wt_path,
            capture_output=True, text=True, timeout=10,
        )
        if cd.returncode == 0:
            common = cd.stdout.strip()
            common_abs = common if os.path.isabs(common) else os.path.join(wt_path, common)
            main_root = os.path.dirname(os.path.normpath(common_abs))
    except Exception:
        pass
    # 检查改动(在 worktree 内 git status)
    try:
        st = subprocess.run(
            ["git", "status", "--porcelain"], cwd=wt_path,
            capture_output=True, text=True, timeout=30,
        )
        has_changes = bool(st.stdout.strip())
    except Exception:
        has_changes = False
    if has_changes:
        # 有改动:保留 worktree(原版 retained),不删,避免丢用户工作
        return
    # 无改动:在主仓库根删除 worktree + 分支
    try:
        subprocess.run(
            ["git", "worktree", "remove", "--force", wt_path],
            cwd=main_root, capture_output=True, text=True, timeout=60,
        )
        # 分支名从路径推导:cc-wf-<slug>
        branch = "cc-wf-" + os.path.basename(wt_path)
        subprocess.run(
            ["git", "branch", "-D", branch],
            cwd=main_root, capture_output=True, text=True, timeout=30,
        )
    except Exception:
        pass


def _extract_structured_output(text: str) -> dict | None:
    """对应原版 extractStructuredOutput:先剥 markdown fence,再花括号配平取首个 JSON 对象。

    第二十四轮:实现已提升为通用函数 ``extract_json_object``
    (ccp.services.hooks.prompt_helpers),供 hooks prompt/agent 与 workflow 共用。
    此处保留薄包装向后兼容(workflow 内部调用)。
    """
    from ccp.services.hooks.prompt_helpers import extract_json_object

    return extract_json_object(text)


def _make_sub_workflow_resolver(cwd: str):
    """构造 resolve_sub_workflow(ref) -> (source, meta)。ref 为 name 或 {scriptPath/name/script}。"""

    def resolve(ref: Any) -> tuple[str, Any]:
        from ccp.services.workflow.script import parse_script

        if isinstance(ref, str):
            found = resolve_named_workflow(cwd, ref)
            if found is None:
                raise WorkflowError(f'Sub-workflow "{ref}" not found')
            source, _ = found
            return source, parse_script(source).meta
        if isinstance(ref, dict):
            source, _ = _resolve_script_source(ref, cwd)
            return source, parse_script(source).meta
        raise WorkflowError(f"Invalid workflow reference: {ref!r}")

    return resolve
