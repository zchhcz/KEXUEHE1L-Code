"""SkillTool。对应原版 packages/builtin-tools/src/tools/SkillTool/。

按名调用 skill。inline 路径:把 skill body 注入主对话(prompt);
fork 路径:派生子 agent 执行(适合重计算/独立上下文)。
- skill body 若含 frontmatter 已剥离
- allowed-tools / model 透传
- 若 skill 已是 command(source=command),委托其 resolve_prompt
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import SKILL_TOOL_NAME

COMMAND_NAME_TAG = "command-name"


class SkillInput(BaseModel):
    skill: str = Field(..., description='The skill name. E.g., "commit", "review-pr", or "pdf"')
    args: str | None = Field(None, description="Optional arguments for the skill")


_PROMPT = (
    "Execute a skill within the main conversation\n\n"
    "When users ask you to perform tasks, check if any of the available skills match. Skills provide "
    "specialized capabilities and domain knowledge.\n\n"
    'When users reference a "slash command" or "/<something>" (e.g., "/commit", "/review-pr"), they are '
    "referring to a skill. Use this tool to invoke it.\n\n"
    "How to invoke:\n"
    "- Use this tool with the skill name and optional arguments\n"
    "- Examples:\n"
    '  - `skill: "pdf"` - invoke the pdf skill\n'
    '  - `skill: "commit", args: "-m \'Fix bug\'"` - invoke with arguments\n'
    '  - `skill: "review-pr", args: "123"` - invoke with arguments\n\n'
    "Important:\n"
    "- Available skills are listed in system-reminder messages in the conversation\n"
    "- When a skill matches the user's request, this is a BLOCKING REQUIREMENT: invoke the relevant Skill "
    "tool BEFORE generating any other response about the task\n"
    "- NEVER mention a skill without actually calling this tool\n"
    "- Do not invoke a skill that is already running\n"
    "- Do not use this tool for built-in CLI commands (like /help, /clear, etc.)\n"
    f"- If you see a <{COMMAND_NAME_TAG}> tag in the current conversation turn, the skill has ALREADY been "
    "loaded - follow the instructions directly instead of calling this tool again\n"
)


class SkillTool(Tool):
    name = SKILL_TOOL_NAME
    search_hint = "invoke a slash-command skill"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = SkillInput

    async def description(self, input_: dict, options: dict) -> str:
        return f"Execute skill: {(input_ or {}).get('skill', '')}"

    async def prompt(self) -> str:
        return _PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        return False  # 同一时刻只跑一个 skill

    def validate_input(self, input_: dict) -> ValidationResult:
        skill = (input_ or {}).get("skill", "").strip()
        if not skill:
            return ValidationResult.fail("skill is required")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        from ccp.skills import get_skill, load_all_skills

        name = args["skill"].strip()
        skill_args = args.get("args") or ""

        # 确保 skill 已加载(惰性)
        cwd = getattr(context, "cwd", None) or __import__("os").getcwd()
        skill = get_skill(name)
        if skill is None:
            load_all_skills(cwd)
            skill = get_skill(name)
        if skill is None:
            return ToolResult(
                data=f"Skill '{name}' not found. Use a listed skill name or check available skills in the system-reminder."
            )

        # command 派生 skill:委托命令的 resolve_prompt
        if skill.source == "command":
            from ccp.commands.registry import get_command

            cmd = get_command(skill.name)
            if cmd is not None and hasattr(cmd, "resolve_prompt"):
                prompt = cmd.resolve_prompt(skill_args, context)
                return ToolResult(
                    data=f"[skill {skill.name} loaded: inline]\n{prompt}",
                    new_messages=[],  # prompt 由调用方注入下一轮 user 消息
                )

        # inline:把 body 注入(调用方应把此内容作为下一轮 user 指令)
        if skill.body:
            content = skill.body
            if skill_args:
                content = f"{content}\n\nArguments: {skill_args}"
            header = f"<{COMMAND_NAME_TAG}>{skill.name}</{COMMAND_NAME_TAG}>\n"
            return ToolResult(data=f"[skill {skill.name} loaded: inline]\n{header}{content}")

        # body 为空(command 且 resolve_prompt 无内容)或需 fork
        runner = getattr(context, "agent_runner", None)
        if runner is not None and skill.model is not None and skill.model != "inherit":
            # fork 路径:派生子 agent
            try:
                report = await runner(
                    prompt=skill.description, subagent_type=None,
                    model=skill.model, run_in_background=False,
                    parent_context=context, on_progress=on_progress,
                )
                return ToolResult(data=f"[skill {skill.name} completed: forked]\n{report}")
            except Exception as e:  # noqa: BLE001
                return ToolResult(data=f"Skill '{name}' fork failed: {e}")

        return ToolResult(
            data=f"Skill '{name}' has no inline instructions and no fork runner available."
        )
