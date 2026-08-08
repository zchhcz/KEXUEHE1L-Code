"""Workflow 类型与错误。对应原版 packages/workflow-engine/src/types.ts。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


# ============================================================================
# 错误  (对应原版 WorkflowError / ScriptError / NonDeterministicError /
#        WorkflowAbortedError / BudgetExhaustedError)
# ============================================================================
class WorkflowError(Exception):
    """workflow 引擎级错误。"""


class ScriptError(WorkflowError):
    """脚本解析/校验失败(meta 非纯字面量 / 含 import / 语法错 / 禁用调用)。"""


class NonDeterministicError(WorkflowError):
    """脚本调用了非确定性原语(time.time/random.random/datetime.now()/uuid4)。"""


class WorkflowAbortedError(WorkflowError):
    """workflow 被 kill(abort 信号)。"""


class BudgetExhaustedError(WorkflowError):
    """token 预算耗尽。"""


# ============================================================================
# meta 块  (对应原版 WorkflowMeta)
# ============================================================================
@dataclass
class WorkflowMeta:
    name: str
    description: str
    when_to_use: str | None = None
    phases: list[dict] = field(default_factory=list)  # [{title, detail?}]

    @staticmethod
    def from_dict(d: Any) -> "WorkflowMeta":
        if not isinstance(d, dict):
            raise ScriptError("meta must be a plain object (dict), not array/null")
        name = d.get("name")
        description = d.get("description")
        if not isinstance(name, str) or not name:
            raise ScriptError("meta.name must be a non-empty string")
        if not isinstance(description, str) or not description:
            raise ScriptError("meta.description must be a non-empty string")
        when_to_use = d.get("whenToUse") or d.get("when_to_use")
        phases = d.get("phases") or []
        if not isinstance(phases, list):
            raise ScriptError("meta.phases must be a list")
        return WorkflowMeta(
            name=name,
            description=description,
            when_to_use=when_to_use if isinstance(when_to_use, str) else None,
            phases=phases,
        )


# ============================================================================
# agent 运行结果  (对应原版 AgentRunResult)
# ============================================================================
@dataclass
class AgentRunResult:
    kind: Literal["ok", "skipped", "dead"] = "ok"
    output: Any = None  # str | dict(结构化)
    usage: dict = field(default_factory=dict)  # {output_tokens, ...}
    model: str | None = None
    tool_count: int = 0
    token_count: int = 0
    reason: str | None = None  # dead 原因
    detail: str | None = None

    def to_return_value(self) -> Any:
        """agent() 返回给脚本的值:ok -> output,其余 -> None。"""
        if self.kind == "ok":
            return self.output
        return None


# ============================================================================
# workflow 运行结果  (对应原版 WorkflowRunResult)
# ============================================================================
@dataclass
class WorkflowRunResult:
    status: Literal["completed", "failed", "killed"]
    return_value: Any = None
    error: str | None = None


# ============================================================================
# 进度事件  (对应原版 8 个事件变体,均带 runId)
# ============================================================================
@dataclass
class ProgressEvent:
    type: str = ""
    run_id: str = ""


@dataclass
class RunStarted(ProgressEvent):
    workflow_name: str = "workflow"
    meta: WorkflowMeta | None = None
    type: str = "run_started"


@dataclass
class PhaseStarted(ProgressEvent):
    phase: str = ""
    type: str = "phase_started"


@dataclass
class PhaseDone(ProgressEvent):
    phase: str = ""
    type: str = "phase_done"


@dataclass
class AgentStarted(ProgressEvent):
    agent_id: int = 0
    label: str | None = None
    phase: str | None = None
    type: str = "agent_started"


@dataclass
class AgentDone(ProgressEvent):
    agent_id: int = 0
    label: str | None = None
    phase: str | None = None
    result: AgentRunResult = field(default_factory=AgentRunResult)
    type: str = "agent_done"


@dataclass
class AgentProgress(ProgressEvent):
    agent_id: int = 0
    label: str | None = None
    phase: str | None = None
    token_count: int = 0
    tool_count: int = 0
    type: str = "agent_progress"


@dataclass
class LogEvent(ProgressEvent):
    message: str = ""
    type: str = "log"


@dataclass
class RunDone(ProgressEvent):
    status: str = "completed"  # completed|failed|killed
    return_value: Any = None
    error: str | None = None
    type: str = "run_done"


# ============================================================================
# journal 条目  (对应原版 JournalEntry)
# ============================================================================
@dataclass
class JournalEntry:
    seq: int  # 调用顺序(单调递增)
    key: str  # sha256(prompt + canonical_params)
    result: Any  # 缓存的返回值(agent() 的 output)
    status: str = "ok"  # ok|dead|skipped
    error: str | None = None
    # P5-15 修复:原仅存 result.output,resume 重建 AgentRunResult 时 usage/model/
    # tool_count/token_count 全默认值(面板显示 "0 tok · 0 tools",model=None)。
    # 这里补齐完整 agent 运行元数据,journal 命中时回放到 cached AgentRunResult。
    usage: dict = field(default_factory=dict)
    model: str | None = None
    tool_count: int = 0
    token_count: int = 0


# ============================================================================
# RunProgress(store reducer 折叠出的每运行状态)
# ============================================================================
@dataclass
class PhaseState:
    title: str
    status: str = "pending"  # pending|running|done
    agents: list[int] = field(default_factory=list)  # agent_id 列表


@dataclass
class AgentState:
    agent_id: int
    label: str | None = None
    phase: str | None = None
    status: str = "running"  # running|ok|dead|skipped
    model: str | None = None
    token_count: int = 0
    tool_count: int = 0
    output: Any = None
    reason: str | None = None


@dataclass
class RunProgress:
    run_id: str
    workflow_name: str = "workflow"
    status: str = "running"  # running|completed|failed|killed
    phases: list[PhaseState] = field(default_factory=list)
    agents: dict[int, AgentState] = field(default_factory=dict)
    token_count: int = 0
    tool_count: int = 0
    updated_at: float = 0.0
    return_value: Any = None
    error: str | None = None
    meta: WorkflowMeta | None = None
