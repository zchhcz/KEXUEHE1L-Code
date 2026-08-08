"""AskUserQuestion 工具。对应原版 packages/builtin-tools/src/tools/AskUserQuestionTool/。

向用户提多选问题以澄清需求/做决策。1-4 个问题,每问 2-4 个选项。
- 权限行为 ask(交由 can_use_tool 回调收集用户答案)
- 回调把 answers 填入 input 再调用 call()
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import ASK_USER_QUESTION_TOOL_NAME, EXIT_PLAN_MODE_V2_TOOL_NAME

CHIP_WIDTH = 12


class QuestionOption(BaseModel):
    label: str = Field(..., description="The display text for this option that the user will see and select. Should be concise (1-5 words) and clearly describe the choice.")
    description: str = Field(..., description="Explanation of what this option means or what will happen if chosen. Useful for providing context about trade-offs or implications.")
    preview: str | None = Field(None, description="Optional preview content rendered when this option is focused. Use for mockups, code snippets, or visual comparisons that help users compare options.")


class Question(BaseModel):
    question: str = Field(..., description="The complete question to ask the user. Should be clear, specific, and end with a question mark.")
    header: str = Field(..., description=f"Very short label displayed as a chip/tag (max {CHIP_WIDTH} chars). Examples: \"Auth method\", \"Library\", \"Approach\".")
    options: list[QuestionOption] = Field(..., min_length=2, max_length=4, description="The available choices for this question. Must have 2-4 options. Each option should be a distinct, mutually exclusive choice (unless multiSelect is enabled). There should be no 'Other' option, that will be provided automatically.")
    multiSelect: bool = Field(False, description="Set to true to allow the user to select multiple options instead of just one. Use when choices are not mutually exclusive.")


class AskUserQuestionInput(BaseModel):
    questions: list[Question] = Field(..., min_length=1, max_length=4, description="Questions to ask the user (1-4 questions)")
    answers: dict[str, str] | None = Field(None, description="User answers collected by the permission component")
    annotations: dict[str, dict] | None = Field(None, description="Optional per-question annotations from the user (e.g., notes on preview selections). Keyed by question text.")
    metadata: dict | None = Field(None, description="Optional metadata for tracking and analytics purposes. Not displayed to user.")


_ASK_PROMPT = (
    "Use this tool when you need to ask the user questions during execution. This allows you to:\n"
    "1. Gather user preferences or requirements\n"
    "2. Clarify ambiguous instructions\n"
    "3. Get decisions on implementation choices as you work\n"
    "4. Offer choices to the user about what direction to take.\n\n"
    "Usage notes:\n"
    "- Users will always be able to select \"Other\" to provide custom text input\n"
    "- Use multiSelect: true to allow multiple answers to be selected for a question\n"
    "- If you recommend a specific option, make that the first option in the list and add \"(Recommended)\" at the end of the label\n\n"
    "Plan mode note: In plan mode, use this tool to clarify requirements or choose between approaches BEFORE finalizing "
    f"your plan. Do NOT use this tool to ask \"Is my plan ready?\" or \"Should I proceed?\" - use {EXIT_PLAN_MODE_V2_TOOL_NAME} "
    f"for plan approval. IMPORTANT: Do not reference \"the plan\" in your questions (e.g., \"Do you have feedback about the "
    f"plan?\", \"Does the plan look good?\") because the user cannot see the plan in the UI until you call "
    f"{EXIT_PLAN_MODE_V2_TOOL_NAME}. If you need plan approval, use {EXIT_PLAN_MODE_V2_TOOL_NAME} instead.\n"
)


class AskUserQuestionTool(Tool):
    name = ASK_USER_QUESTION_TOOL_NAME
    search_hint = "prompt the user with a multiple-choice question"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = AskUserQuestionInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Asks the user multiple choice questions to gather information, clarify ambiguity, understand preferences, make decisions or offer them choices."

    async def prompt(self) -> str:
        return _ASK_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def requires_user_interaction(self) -> bool:
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        questions = (input_ or {}).get("questions", [])
        # 问题文本唯一
        texts = [q.get("question") for q in questions]
        if len(texts) != len(set(texts)):
            return ValidationResult.fail("Question texts must be unique.")
        # 每问选项 label 唯一
        for q in questions:
            labels = [o.get("label") for o in q.get("options", [])]
            if len(labels) != len(set(labels)):
                return ValidationResult.fail("Option labels must be unique within each question.")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        questions = args.get("questions", [])
        answers = args.get("answers") or {}
        annotations = args.get("annotations")

        # 若回调已收集 answers,直接返回
        if answers:
            out = f"User has answered your questions: "
            parts = []
            for q in questions:
                qtext = q.get("question", "")
                ans = answers.get(qtext, "")
                parts.append(f'"{qtext}"="{ans}"')
            out += ", ".join(parts) + ". You can now continue with the user's answers in mind."
            return ToolResult(data=out)

        # 无 answers:说明未走交互回调(非交互会话)。返回提示。
        return ToolResult(
            data="[AskUserQuestion: no interactive answer channel available. "
            "Provide answers via the permission callback, or restate as a direct question.]"
        )
