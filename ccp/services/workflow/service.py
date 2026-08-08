"""Workflow 服务单例。对应原版 src/workflow/service.ts (getWorkflowService) +
taskRegistrar + attachRunStatePersistence + installWorkflowNotifications。

工具与面板共享同一 service/ports/store。start_run 后台启动 run_workflow(不阻塞
工具返回),kill 经 cancel_event 传播到所有 agent。
"""

from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ccp.services.workflow.engine import RunWorkflowOptions, WorkflowHost, format_value, run_workflow
from ccp.services.workflow.persistence import attach_persistence
from ccp.services.workflow.store import WorkflowStore, render_run_summary
from ccp.services.workflow.types import RunProgress


@dataclass
class RunBinding:
    run_id: str
    workflow_name: str
    cancel_event: asyncio.Event
    task: asyncio.Task | None = None
    workflow_file: str | None = None
    summary: str | None = None
    status: str = "running"  # running|completed|failed|killed


def _new_run_id() -> str:
    # 确定性约束:run_id 是标识,不影响脚本内 key(脚本内禁用 uuid4,但 run_id 由 host 生成)
    return "wf_" + uuid.uuid4().hex[:12]


class WorkflowService:
    """单例服务。get_workflow_service() 返回进程内唯一实例。"""

    def __init__(self) -> None:
        self.store = WorkflowStore()
        self._bindings: dict[str, RunBinding] = {}
        self._runs_dir: str | None = None
        self._persistence_attached = False
        self._on_notification: Callable | None = None

    def configure(
        self,
        *,
        cwd: str,
        on_notification: Callable | None = None,
    ) -> None:
        """设定运行目录(cwd/.claude/workflow-runs)+ 挂持久化/通知订阅。幂等。"""
        runs_dir = str(Path(cwd) / ".claude" / "workflow-runs")
        self._runs_dir = runs_dir
        Path(runs_dir).mkdir(parents=True, exist_ok=True)
        self._on_notification = on_notification
        if not self._persistence_attached:
            attach_persistence(runs_dir, self.store)
            from ccp.services.workflow.notifications import install_workflow_notifications

            install_workflow_notifications(self.store, on_notification=on_notification)
            self._persistence_attached = True

    @property
    def runs_dir(self) -> str:
        return self._runs_dir or str(Path.cwd() / ".claude" / "workflow-runs")

    # ── 启动 ──────────────────────────────────────────────────
    async def start_run(
        self,
        *,
        host: WorkflowHost,
        script: str,
        args: Any = None,
        workflow_name: str = "workflow",
        run_id: str | None = None,
        resume_from_run_id: str | None = None,
        max_concurrency: int | None = None,
        script_changed: bool = False,
        on_progress: Callable | None = None,
    ) -> tuple[str, asyncio.Event]:
        """后台启动一个 workflow。返回 (run_id, cancel_event)。不阻塞。"""
        rid = run_id or resume_from_run_id or _new_run_id()
        cancel_event = asyncio.Event()

        # 配置(若未配置)
        if self._runs_dir is None:
            self.configure(cwd=host.cwd, on_notification=self._on_notification)

        # 绑定 host.runs_dir 到 service 的 runs_dir
        host.runs_dir = self.runs_dir

        def _progress(event: Any) -> None:
            self.store.apply(event)
            if on_progress is not None:
                try:
                    on_progress(event)
                except Exception:
                    pass

        opts = RunWorkflowOptions(
            script=script,
            run_id=rid,
            host=host,
            args=args,
            workflow_name=workflow_name,
            max_concurrency=max_concurrency,
            resume=bool(resume_from_run_id),
            script_changed=script_changed,
            cancel_event=cancel_event,
            on_progress=_progress,
        )

        async def _runner() -> None:
            binding = self._bindings.get(rid)
            try:
                result = await run_workflow(opts)
                if binding is not None:
                    binding.summary = format_value(result.return_value) if result.status == "completed" else (result.error or result.status)
                    binding.status = result.status
            except asyncio.CancelledError:
                # P5-7 修复:Py3.11+ CancelledError 属 BaseException,不被 except Exception
                # 捕获 -> kill 时 binding.status 卡 "running"。显式标 killed 后重抛
                if binding is not None:
                    binding.summary = "workflow killed"
                    binding.status = "killed"
                raise
            except Exception as e:
                if binding is not None:
                    binding.summary = f"workflow crashed: {e}"
                    binding.status = "failed"

        task = asyncio.create_task(_runner())
        binding = RunBinding(
            run_id=rid, workflow_name=workflow_name, cancel_event=cancel_event, task=task,
        )
        self._bindings[rid] = binding
        return rid, cancel_event

    # ── 控制 ──────────────────────────────────────────────────
    def kill(self, run_id: str) -> bool:
        """中止一个运行(传播到所有 agent)。对应原版 taskRegistrar.kill。"""
        b = self._bindings.get(run_id)
        if b is None:
            return False
        b.cancel_event.set()
        if b.task is not None and not b.task.done():
            b.task.cancel()
        return True

    def get_binding(self, run_id: str) -> RunBinding | None:
        return self._bindings.get(run_id)

    def get_run(self, run_id: str) -> RunProgress | None:
        return self.store.get(run_id)

    def list_runs(self, *, active_only: bool = False) -> list[RunProgress]:
        return self.store.list_runs(active_only=active_only)

    def render_panel(self, *, active_only: bool = True) -> str:
        """对应原版 /workflows 面板(纯文本简化版)。"""
        runs = self.list_runs(active_only=active_only)
        if not runs:
            return "No workflows. (running: 0)"
        lines = [f"Workflows ({len(runs)} {'active' if active_only else 'total'}):", ""]
        for r in runs:
            lines.append(render_run_summary(r))
            lines.append("")
        return "\n".join(lines)


# ============================================================================
# 进程单例
# ============================================================================
_SERVICE: WorkflowService | None = None


def get_workflow_service() -> WorkflowService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = WorkflowService()
    return _SERVICE
