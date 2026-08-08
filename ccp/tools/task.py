"""Task (Agent) 工具。对应原版 packages/builtin-tools/src/tools/AgentTool/。

派生子 agent 执行复杂多步任务。子 agent 复用 QueryEngine,拥有独立上下文,
结果提取后子 agent 消息释放,不污染主对话上下文。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import AGENT_TOOL_NAME, LEGACY_AGENT_TOOL_NAME


class TaskInput(BaseModel):
    description: str = Field(..., description="A short (3-5 word) description of the task.")
    prompt: str = Field(..., description="The task for the agent to perform.")
    subagent_type: str | None = Field(None, description="The type of specialized agent to use.")
    run_in_background: bool | None = Field(False, description="Run the agent in the background.")
    model: str | None = Field(None, description="Optional model override for this agent.")


_TASK_PROMPT = """\
Launch a new agent to handle complex, multi-step tasks. The agent runs with its own context and tools.

When to use:
- The task matches an available agent type's description.
- Independent work to run in parallel, or research that would fill your context with raw output you won't need again.
- A single multi-step task that benefits from focused attention.

Notes:
- The agent's final report is returned to you (not shown to the user directly) - relay what matters.
- Do NOT duplicate work the agent is doing - if you delegate research, don't also perform the same searches.
- If you ARE the subagent, execute directly; do not re-delegate.
"""


class TaskTool(Tool):
    name = AGENT_TOOL_NAME
    aliases = [LEGACY_AGENT_TOOL_NAME]  # "Task" 作为 legacy 别名(S6 修复)
    input_schema = TaskInput
    max_result_size_chars = 100_000

    async def description(self, input_: dict, options: dict) -> str:
        return f"Launch agent: {(input_ or {}).get('description', 'task')}"

    async def prompt(self) -> str:
        return _TASK_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        # agent 可能写文件,视为非只读
        return False

    def validate_input(self, input_: dict) -> ValidationResult:
        if not (input_ or {}).get("prompt"):
            return ValidationResult.fail("prompt is required")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        prompt = args["prompt"]
        subagent_type = args.get("subagent_type")
        run_in_bg = args.get("run_in_background", False)
        model = args.get("model")

        # 通过 context 上的 agent_runner 回调派生子 agent(由 QueryEngine 注入,避免循环依赖)
        runner = getattr(context, "agent_runner", None)
        if runner is None:
            return ToolResult(
                data="[Agent runner not available in this context. Cannot launch subagent.]"
            )
        try:
            report = await runner(
                prompt=prompt,
                subagent_type=subagent_type,
                model=model,
                run_in_background=run_in_bg,
                parent_context=context,
                on_progress=on_progress,
            )
            return ToolResult(data=str(report) if report is not None else "[agent completed with no output]")
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"Agent failed: {e}")
