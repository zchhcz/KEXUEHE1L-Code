"""压缩摘要 prompt。对应原版 src/services/compact/prompt.ts。

NO_TOOLS_PREAMBLE + BASE_COMPACT_PROMPT(9 节)+ NO_TOOLS_TRAILER + get_compact_prompt +
get_compact_user_summary_message。
"""

from __future__ import annotations

NO_TOOLS_PREAMBLE = (
    "CRITICAL: Respond with TEXT ONLY. Do NOT call any tools. Do NOT use XML tags other than "
    "those specified. Do NOT use markdown headers. Use the format below exactly."
)

NO_TOOLS_TRAILER = (
    "Ensure your response consists ONLY of the <analysis> and <summary> sections. "
    "Do not call any tools. Do not include any other text."
)

BASE_COMPACT_PROMPT = """Your task is to create a detailed summary of the conversation so far, paying close attention to the user's messages and any important details that would be necessary for continuing the conversation.

Please provide your response in the following format:

<analysis>
- Analyze the conversation and identify the key elements. Pay special attention to the user's explicit requests and any important details that would be necessary for continuing the conversation.
</analysis>

<summary>
- Primary Request and Intent: Detail the user's primary request and intent.
- Key Technical Concepts: List any key technical concepts, tools, or frameworks mentioned.
- Files and Code Sections: List any files read, written, or modified, with code snippets.
- Errors and Fixes: Note any errors encountered and how they were fixed.
- Problem Solving: Document any problems solved and solutions found.
- All User Messages: Include ALL user messages verbatim or summarized.
- Pending Tasks: List any pending or incomplete tasks.
- Current Work: Describe the current state of work.
- Optional Next Step: Suggest the next step to take.
</summary>"""


def get_compact_prompt(custom_instructions: str | None = None) -> str:
    """组装压缩 prompt。对应原版 getCompactPrompt。"""
    prompt = f"{NO_TOOLS_PREAMBLE}\n\n{BASE_COMPACT_PROMPT}"
    if custom_instructions:
        prompt += f"\n\nAdditional Instructions:\n{custom_instructions}"
    prompt += f"\n\n{NO_TOOLS_TRAILER}"
    return prompt


def get_compact_user_summary_message(summary: str, suppress_follow_up: bool = False,
                                    transcript_path: str | None = None,
                                    recent_messages_preserved: bool = False) -> str:
    """格式化压缩后的 user 摘要消息。对应原版 getCompactUserSummaryMessage。

    - 剥 <analysis> 块,<summary> 标签替换为 "Summary:" 头。
    - 基础文案:"This session is being continued from a previous conversation..."
    - 附 transcript 路径。
    - suppress_follow_up:要求不追问直接续。
    """
    text = summary
    # 剥 <analysis>...</analysis>
    import re
    text = re.sub(r"<analysis>.*?</analysis>", "", text, flags=re.DOTALL).strip()
    # <summary>...</summary> -> Summary: ...
    m = re.search(r"<summary>(.*?)</summary>", text, flags=re.DOTALL)
    if m:
        text = m.group(1).strip()
        text = "Summary:\n" + text
    else:
        text = "Summary:\n" + text

    prefix = (
        "This session is being continued from a previous conversation that ran out of context. "
        "The conversation has been compacted and the important details have been preserved above.\n\n"
    )
    suffix = ""
    if recent_messages_preserved:
        suffix += "Recent messages have been preserved in full. "
    if transcript_path:
        suffix += (
            "If you need specific details from before compaction, "
            f"read the full transcript at: {transcript_path}"
        )
    if suppress_follow_up:
        suffix += (
            "\n\nContinue the conversation from where it left off without asking the user any "
            "further questions. Resume directly."
        )
    return (prefix + text + ("\n" + suffix if suffix else "")).strip()
