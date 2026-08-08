"""Workflow 子系统。对应原版 src/workflow/ + packages/workflow-engine/。

确定性多 agent 编排:模型写一段 Python 脚本,引擎提供 agent/pipeline/parallel/
phase/log/workflow/args/budget 原语,跑出确定性可重放的结果。

脚本约定(Python,非 JS):
- 模块级 `meta = {"name": ..., "description": ..., "phases": [...]}`(纯字面量)
- 定义 `async def main():` 返回结果,引擎 `await main()`
- 原语作为全局名注入,main() 内可直接调用
- 禁止 import / 禁止非确定性调用(time.time/random.random/datetime.now()/uuid4)
- 同脚本+同 args+同调用顺序 -> journal 100% 命中,resume 秒回

模块布局:
- types.py      运行结果 / 进度事件 / meta / 错误
- constants.py  并发上限 / agent 上限 / items 上限 / 保留运行数
- budget.py     token 预算(total/spent/remaining,硬上限)
- semaphore.py  可取消的异步信号量
- script.py     parseScript:meta 提取(AST)/ 静态禁用扫描 / exec
- journal.py    JournalStore:append/read(truncate)/ 文件持久化
- engine.py     runWorkflow + makeHooks(原语实现)+ EngineContext
- store.py      RunProgress reducer + 内存 store
- persistence.py state.json 原子写 + cleanupOldRuns
- service.py    WorkflowService 单例(工具/面板共享)
- registry.py   命名工作流解析(.claude/workflows/<name>.py)
- notifications.py  running->terminal 转换 -> 任务通知
"""

from ccp.services.workflow.engine import run_workflow
from ccp.services.workflow.service import get_workflow_service
from ccp.services.workflow.types import (
    AgentRunResult,
    WorkflowMeta,
    WorkflowRunResult,
)

__all__ = [
    "run_workflow",
    "get_workflow_service",
    "WorkflowMeta",
    "WorkflowRunResult",
    "AgentRunResult",
]
