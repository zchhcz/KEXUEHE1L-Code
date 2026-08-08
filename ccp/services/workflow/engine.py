"""Workflow 引擎核心。对应原版 packages/workflow-engine/src/engine/runWorkflow.ts +
primitives(agent/pipeline/parallel/phase/log/workflow)+ createEngineContext + makeHooks。

原语语义(忠实于原版):
- agent(prompt, opts?):分配 agent_id + 总数检查 -> 算 key -> journal 命中则回放,
  否则取信号量(临界区内查 abort/budget)-> 跑 backend -> 写 journal -> 返回 output。
  dead/skipped -> 返回 None(脚本用 .filter(None) 过滤)。
- parallel(thunks):barrier,asyncio.gather + return_exceptions,异常->None。>4096 报错。
- pipeline(items, *stages):无 barrier,每 item 串行跑各 stage,items 并发;stage 抛->item None。
  stage 回调 (prev, item, index),stage1 的 prev=item。>4096 报错。
- phase(title):结束上一 phase(phase_done)+ 开新 phase(phase_started)。
- log(msg):发 LogEvent。
- workflow(ref, args):子 workflow,共享资源(semaphore/budget/计数),depth+1,仅一层嵌套。
- args:全局,run_workflow 注入。
- budget:Budget 对象,total/spent/remaining/check。

错误吞噬(原版已知不对称):parallel/pipeline 把所有异常(含 abort/budget)转 None,
只有顶层 agent() 的 abort/budget 抛出会传播到 failed/killed。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ccp.services.workflow.budget import Budget
from ccp.services.workflow.constants import (
    DEFAULT_MAX_CONCURRENCY,
    MAX_CONCURRENCY,
    MAX_ITEMS_PER_CALL,
    MAX_TOTAL_AGENTS,
)
from ccp.services.workflow.journal import JournalStore
from ccp.services.workflow.script import ParsedScript, parse_script
from ccp.services.workflow.semaphore import CancelSemaphore
from ccp.services.workflow.types import (
    AgentDone,
    AgentProgress,
    AgentRunResult,
    AgentStarted,
    BudgetExhaustedError,
    JournalEntry,
    LogEvent,
    PhaseDone,
    PhaseStarted,
    RunDone,
    RunStarted,
    WorkflowAbortedError,
    WorkflowError,
    WorkflowMeta,
    WorkflowRunResult,
)


# ============================================================================
# Host 接口(引擎不检查其内部,由 host 适配器解包)
# ============================================================================
@dataclass
class WorkflowHost:
    """host 适配器。run_agent 是 backend(agent 实际执行者)。"""

    run_agent: Callable[[str, dict, asyncio.Event | None, Callable | None], Awaitable[AgentRunResult]]
    cwd: str
    runs_dir: str = ".claude/workflow-runs"
    # 解析子 workflow 脚本:ref(str name | {scriptPath|name|script}) -> (source, meta)
    resolve_sub_workflow: Callable[[Any], tuple[str, WorkflowMeta | None]] | None = None


@dataclass
class RunWorkflowOptions:
    script: str
    run_id: str
    host: WorkflowHost
    args: Any = None
    workflow_name: str | None = None
    max_concurrency: int | None = None
    resume: bool = False
    script_changed: bool = False
    cancel_event: asyncio.Event | None = None
    on_progress: Callable[[Any], None] | None = None


# ============================================================================
# 引擎上下文(SharedResources + journal 状态 + host)
# ============================================================================
@dataclass
class _Box:
    """可变单值盒子(对应原版 {value: n} 计数器)。"""
    value: int = 0


@dataclass
class EngineContext:
    run_id: str
    workflow_name: str
    host: WorkflowHost
    cancel_event: asyncio.Event | None
    on_progress: Callable[[Any], None] | None
    # SharedResources(子 workflow 共享同一份)
    semaphore: CancelSemaphore
    budget: Budget
    agent_count: _Box
    agent_id_seq: _Box
    depth: int = 0
    # journal
    journal: list[JournalEntry] = field(default_factory=list)
    # P5-8 修复:journal_index/next_seq 改用 _Box(可变引用),子 workflow 共享同一
    # 计数器;原 int 按值复制,子 workflow 递增后父 ctx 不感知 -> 父在子 workflow
    # 后调 agent() 时 journal_index 指向子 workflow 之前条目(key 不匹配),next_seq
    # 回退与新条目 seq 碰撞。
    journal_index: _Box = field(default_factory=_Box)
    next_seq: _Box = field(default_factory=_Box)
    journal_invalidated: bool = False
    journal_store: JournalStore | None = None
    # 当前 phase
    current_phase: str | None = None
    # meta
    meta: WorkflowMeta | None = None


# ============================================================================
# Hooks(原语闭包,绑定到 ctx)
# ============================================================================
@dataclass
class Hooks:
    agent: Callable[..., Awaitable[Any]]
    parallel: Callable[[list], Awaitable[list]]
    pipeline: Callable[..., Awaitable[list]]
    phase: Callable[[str], None]
    log: Callable[[str], None]
    workflow: Callable[..., Awaitable[Any]]


def _emit(ctx: EngineContext, event: Any) -> None:
    if ctx.on_progress is not None:
        try:
            ctx.on_progress(event)
        except Exception:
            pass


def _canonical_params(opts: dict) -> str:
    """agent 调用 key 的参数规范化:丢 label/phase(显示用),排序键,稳定 JSON。"""
    dropped = {k: v for k, v in opts.items() if k not in ("label", "phase")}
    return json.dumps(dropped, sort_keys=True, ensure_ascii=False, default=str)


def _agent_call_key(prompt: str, opts: dict) -> str:
    """对应原版 agentCallKey = sha256(prompt + canonical_params)。"""
    h = hashlib.sha256()
    h.update(prompt.encode("utf-8"))
    h.update(b"\n")
    h.update(_canonical_params(opts).encode("utf-8"))
    return h.hexdigest()


def _emit_terminal_phase_done(ctx: EngineContext) -> None:
    """run_done 前补发最后一 phase 的 phase_done(否则 UI 永远 running)。"""
    if ctx.current_phase is not None:
        _emit(ctx, PhaseDone(run_id=ctx.run_id, phase=ctx.current_phase))
        ctx.current_phase = None


def make_hooks(ctx: EngineContext, run_sub_workflow: Callable[..., Awaitable[Any]]) -> Hooks:
    """构造原语闭包。对应原版 makeHooks。"""

    async def agent(prompt: str, opts: dict | None = None) -> Any:
        opts = opts or {}
        # 1. 总数检查(在分配 agentId 前)
        if ctx.agent_count.value >= MAX_TOTAL_AGENTS:
            raise WorkflowError(
                f"Maximum total agents ({MAX_TOTAL_AGENTS}) reached in this workflow"
            )
        ctx.agent_id_seq.value += 1
        agent_id = ctx.agent_id_seq.value
        label = opts.get("label")
        phase = opts.get("phase") or ctx.current_phase
        key = _agent_call_key(prompt, opts)

        # 2. journal 命中?
        if (
            not ctx.journal_invalidated
            and ctx.journal_index.value < len(ctx.journal)
            and ctx.journal[ctx.journal_index.value].key == key
        ):
            entry = ctx.journal[ctx.journal_index.value]
            ctx.journal_index.value += 1
            cached = AgentRunResult(
                kind=entry.status if entry.status in ("ok", "dead", "skipped") else "ok",
                output=entry.result,
                detail=entry.error,
                usage=entry.usage or {},
                model=entry.model,
                tool_count=entry.tool_count or 0,
                token_count=entry.token_count or 0,
            )
            _emit(ctx, AgentStarted(run_id=ctx.run_id, agent_id=agent_id, label=label, phase=phase))
            _emit(ctx, AgentDone(run_id=ctx.run_id, agent_id=agent_id, label=label, phase=phase, result=cached))
            return cached.to_return_value()
        elif (
            not ctx.journal_invalidated
            and ctx.journal_index.value < len(ctx.journal)
        ):
            # P5-5 修复:journal 有条目但 key 不匹配(分歧)。原版设 journalInvalidated
            # + 截断内存 journal 到前缀 + journalStore.truncate 删分歧条目;Python 端
            # 缺失 -> 旧分歧条目永留文件,每次 replay 先碰 stale key 再 live,多次
            # resume 后文件膨胀、seq 空间混乱。这里补齐:标记失效 + in-place 截断
            # (用 del 保留 list 引用,子 workflow 共享同一 list) + 删 on-disk 分歧条目。
            ctx.journal_invalidated = True
            del ctx.journal[ctx.journal_index.value:]
            if ctx.journal_store is not None:
                try:
                    ctx.journal_store.truncate(ctx.run_id)
                except Exception:
                    pass

        # 3. live:计数 + 临界区
        ctx.agent_count.value += 1
        await ctx.semaphore.acquire(ctx.cancel_event)
        try:
            if ctx.cancel_event is not None and ctx.cancel_event.is_set():
                raise WorkflowAbortedError("workflow aborted")
            ctx.budget.check(0)
            _emit(ctx, AgentStarted(run_id=ctx.run_id, agent_id=agent_id, label=label, phase=phase))

            def _progress(token_count: int, tool_count: int) -> None:
                _emit(ctx, AgentProgress(
                    run_id=ctx.run_id, agent_id=agent_id, label=label, phase=phase,
                    token_count=token_count, tool_count=tool_count,
                ))

            try:
                result = await ctx.host.run_agent(prompt, opts, ctx.cancel_event, _progress)
            except WorkflowAbortedError:
                raise
            except BudgetExhaustedError:
                raise
            except Exception as e:
                result = AgentRunResult(kind="dead", reason="runagent-threw", detail=str(e))

            # 记账预算(若 backend 报告了 output token)
            usage = result.usage or {}
            out_tok = usage.get("output_tokens") or usage.get("outputTokens") or 0
            if out_tok:
                ctx.budget.charge(int(out_tok))

            _emit(ctx, AgentDone(run_id=ctx.run_id, agent_id=agent_id, label=label, phase=phase, result=result))

            # 4. 写 journal
            entry = JournalEntry(
                seq=ctx.next_seq.value,
                key=key,
                result=result.output,
                status=result.kind,
                error=result.detail if result.kind == "dead" else None,
                usage=result.usage or {},
                model=result.model,
                tool_count=result.tool_count,
                token_count=result.token_count,
            )
            ctx.next_seq.value += 1
            ctx.journal.append(entry)
            ctx.journal_index.value += 1
            if ctx.journal_store is not None:
                try:
                    ctx.journal_store.append(ctx.run_id, entry)
                except Exception:
                    pass
            return result.to_return_value()
        finally:
            ctx.semaphore.release()

    async def parallel(thunks: list) -> list:
        if len(thunks) > MAX_ITEMS_PER_CALL:
            raise WorkflowError(
                f"parallel() accepts at most {MAX_ITEMS_PER_CALL} items, got {len(thunks)}"
            )
        coros = []
        for t in thunks:
            if not callable(t):
                raise WorkflowError("parallel() thunks must be callables returning awaitables")
            coros.append(t())
        raw = await asyncio.gather(*coros, return_exceptions=True)
        out: list = []
        for r in raw:
            # P5-6 修复:CancelledError/WorkflowAbortedError 表示 kill,必须传播;
            # 其余异常(含 budget/item 错误)按原版吞为 None
            if isinstance(r, (asyncio.CancelledError, WorkflowAbortedError)):
                raise r
            if isinstance(r, BaseException):
                out.append(None)
            else:
                out.append(r)
        return out

    async def pipeline(items: list, *stages: Callable) -> list:
        if len(items) > MAX_ITEMS_PER_CALL:
            raise WorkflowError(
                f"pipeline() accepts at most {MAX_ITEMS_PER_CALL} items, got {len(items)}"
            )
        if not stages:
            return list(items)

        async def _run_one(item: Any, index: int) -> Any:
            prev: Any = item
            for stage in stages:
                try:
                    prev = await stage(prev, item, index)
                except (asyncio.CancelledError, WorkflowAbortedError):
                    # P5-6 修复:kill/abort 传播,不吞
                    raise
                except BaseException:
                    # 该 item 整条链路废弃 -> None,其余 item 不受影响
                    return None
            return prev

        coros = [_run_one(it, i) for i, it in enumerate(items)]
        return await asyncio.gather(*coros)

    def phase(title: str) -> None:
        if ctx.current_phase is not None:
            _emit(ctx, PhaseDone(run_id=ctx.run_id, phase=ctx.current_phase))
        ctx.current_phase = title
        _emit(ctx, PhaseStarted(run_id=ctx.run_id, phase=title))

    def log(message: str) -> None:
        _emit(ctx, LogEvent(run_id=ctx.run_id, message=str(message)))

    async def workflow(name_or_ref: Any, sub_args: Any = None) -> Any:
        return await run_sub_workflow(name_or_ref, sub_args)

    return Hooks(agent=agent, parallel=parallel, pipeline=pipeline, phase=phase, log=log, workflow=workflow)


# ============================================================================
# runWorkflow(引擎入口)
# ============================================================================
def _clamp_concurrency(n: int | None) -> int:
    if n is None:
        return DEFAULT_MAX_CONCURRENCY
    return max(1, min(MAX_CONCURRENCY, int(n)))


def _create_engine_context(opts: RunWorkflowOptions, parsed: ParsedScript) -> EngineContext:
    journal_store = JournalStore(opts.host.runs_dir)
    # 加载 journal
    journal: list[JournalEntry] = []
    journal_invalidated = False
    if opts.resume and not opts.script_changed:
        journal = journal_store.read(opts.run_id)
    elif opts.script_changed:
        journal_store.truncate(opts.run_id)
        journal_invalidated = True

    ctx = EngineContext(
        run_id=opts.run_id,
        workflow_name=opts.workflow_name or (parsed.meta.name if parsed.meta else "workflow"),
        host=opts.host,
        cancel_event=opts.cancel_event,
        on_progress=opts.on_progress,
        semaphore=CancelSemaphore(_clamp_concurrency(opts.max_concurrency)),
        budget=Budget(total=None),  # v1:无 turn 级预算注入(budgetTotal=null)
        agent_count=_Box(0),
        agent_id_seq=_Box(0),
        depth=0,
        journal=journal,
        journal_index=_Box(0),
        next_seq=_Box(max((e.seq for e in journal), default=-1) + 1),
        journal_invalidated=journal_invalidated,
        journal_store=journal_store,
        meta=parsed.meta,
    )
    return ctx


def _make_run_sub_workflow(
    ctx: EngineContext, opts: RunWorkflowOptions
) -> Callable[..., Awaitable[Any]]:
    """构造子 workflow 运行器。共享 ctx 资源,depth+1,仅一层嵌套。"""

    async def run_sub_workflow(name_or_ref: Any, sub_args: Any = None) -> Any:
        if ctx.depth >= 1:
            raise WorkflowError("workflow() nesting is limited to one level")
        if ctx.host.resolve_sub_workflow is None:
            raise WorkflowError("host does not support sub-workflows (resolve_sub_workflow missing)")
        source, _meta = ctx.host.resolve_sub_workflow(name_or_ref)
        sub_parsed = parse_script(source)
        # 共享资源:复用 ctx 的 semaphore/budget/计数器,仅 depth+1
        sub_ctx = EngineContext(
            run_id=ctx.run_id,
            workflow_name=sub_parsed.meta.name if sub_parsed.meta else "workflow",
            host=ctx.host,
            cancel_event=ctx.cancel_event,
            on_progress=ctx.on_progress,
            semaphore=ctx.semaphore,
            budget=ctx.budget,
            agent_count=ctx.agent_count,
            agent_id_seq=ctx.agent_id_seq,
            depth=ctx.depth + 1,
            journal=ctx.journal,
            journal_index=ctx.journal_index,
            next_seq=ctx.next_seq,
            journal_invalidated=ctx.journal_invalidated,
            journal_store=ctx.journal_store,
            meta=sub_parsed.meta,
        )
        sub_hooks = make_hooks(sub_ctx, _make_run_sub_workflow(sub_ctx, opts))
        return await sub_parsed.execute(sub_hooks, sub_args, sub_ctx.budget)

    return run_sub_workflow


async def run_workflow(opts: RunWorkflowOptions) -> WorkflowRunResult:
    """对应原版 runWorkflow。"""
    # 1. 解析(引擎再解析一次,tool 路径已校验过)
    try:
        parsed = parse_script(opts.script)
    except WorkflowError as e:
        _emit(opts, RunDone(run_id=opts.run_id, status="failed", error=str(e)))
        return WorkflowRunResult(status="failed", error=str(e))

    ctx = _create_engine_context(opts, parsed)

    # 2. run_started
    _emit(ctx, RunStarted(
        run_id=ctx.run_id, workflow_name=ctx.workflow_name, meta=parsed.meta,
    ))

    run_sub_workflow = _make_run_sub_workflow(ctx, opts)
    hooks = make_hooks(ctx, run_sub_workflow)

    # 3. 执行
    try:
        return_value = await parsed.execute(hooks, opts.args, ctx.budget)
        result = WorkflowRunResult(status="completed", return_value=return_value)
    except WorkflowAbortedError:
        _emit_terminal_phase_done(ctx)
        _emit(ctx, RunDone(run_id=ctx.run_id, status="killed"))
        return WorkflowRunResult(status="killed")
    except BudgetExhaustedError as e:
        _emit_terminal_phase_done(ctx)
        _emit(ctx, RunDone(run_id=ctx.run_id, status="failed", error=str(e)))
        return WorkflowRunResult(status="failed", error=str(e))
    except WorkflowError as e:
        _emit_terminal_phase_done(ctx)
        _emit(ctx, RunDone(run_id=opts.run_id, status="failed", error=str(e)))
        return WorkflowRunResult(status="failed", error=str(e))
    except Exception as e:  # 脚本运行时异常
        _emit_terminal_phase_done(ctx)
        _emit(ctx, RunDone(run_id=opts.run_id, status="failed", error=str(e)))
        return WorkflowRunResult(status="failed", error=str(e))

    # 4. 正常完成
    _emit_terminal_phase_done(ctx)
    _emit(ctx, RunDone(
        run_id=ctx.run_id, status="completed",
        return_value=return_value, error=None,
    ))
    return result


def format_value(v: Any, limit: int = 500) -> str:
    """对应原版 formatValue:string 切片 500,否则 JSON 切片 500。"""
    if v is None:
        return "(no return value)"
    if isinstance(v, str):
        return v[:limit]
    try:
        s = json.dumps(v, ensure_ascii=False, default=str)
        return s[:limit]
    except (TypeError, ValueError):
        return str(v)[:limit]
