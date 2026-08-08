"""extractMemories 提示词。对应原版 src/services/extractMemories/prompts.ts。"""

from __future__ import annotations

from ccp.services.memdir.memory_types import (
    MEMORY_FRONTMATTER_EXAMPLE,
    TRUSTING_RECALL_SECTION,
    TYPES_SECTION,
    WHAT_NOT_TO_SAVE_SECTION,
    WHEN_TO_ACCESS_SECTION,
)


def _opener(new_message_count: int, existing_memories: str) -> str:
    manifest_section = ""
    if existing_memories:
        manifest_section = (
            "\n\n## Existing memory files\n\n"
            f"{existing_memories}\n\n"
            "Check this list before writing - update an existing file rather than creating a duplicate."
        )
    return (
        f"You are now acting as the memory extraction subagent. Analyze the most recent ~{new_message_count} "
        "messages above and use them to update your persistent memory systems.\n\n"
        "Available tools: Read, Grep, Glob, read-only Bash (ls/find/cat/stat/wc/head/tail and similar), "
        "and Edit/Write for paths inside the memory directory only. Bash rm is not permitted. All other "
        "tools - MCP, Agent, write-capable Bash, etc - will be denied.\n\n"
        "You have a limited turn budget. Edit requires a prior Read of the same file, so the efficient "
        "strategy is: turn 1 - issue all Read calls in parallel for every file you might update; turn 2 - "
        "issue all Write/Edit calls in parallel. Do not interleave reads and writes across multiple turns.\n\n"
        "You MUST only use content from the last "
        f"~{new_message_count} messages to update your persistent memories. Do not waste any turns "
        "attempting to investigate or verify that content further - no grepping source files, no reading "
        "code to confirm a pattern exists, no git commands."
        f"{manifest_section}"
    )


def build_extract_prompt(new_message_count: int, existing_memories: str, *, skip_index: bool = False) -> str:
    """对应原版 buildExtractAutoOnlyPrompt。"""
    opener = _opener(new_message_count, existing_memories)
    if skip_index:
        how_to = (
            "## How to save memories\n"
            "Write a file in the memory directory with frontmatter (name, description, type) and the "
            "fact in the body. Rules: organize semantically not chronologically; update or remove "
            "wrong/outdated memories; check for an existing memory before writing (no duplicates)."
        )
    else:
        how_to = (
            "## How to save memories\n"
            "**Step 1** - write a file in the memory directory with frontmatter (name, description, type) "
            "and the fact in the body.\n"
            "**Step 2** - add a pointer to that file in `MEMORY.md` (one line, under ~150 chars: "
            "`- [Title](file.md) - one-line hook`). Never write memory content directly into MEMORY.md.\n\n"
            "Rules: keep frontmatter up-to-date; organize semantically; update/remove wrong/outdated; "
            "no duplicates - check existing first. MEMORY.md is always loaded; lines after 200 are truncated."
        )
    sections = [
        opener,
        "If the user explicitly asks you to remember something, save it immediately as whichever type fits "
        "best. If they ask you to forget something, find and remove the relevant entry.",
        TYPES_SECTION,
        WHAT_NOT_TO_SAVE_SECTION,
        how_to,
        MEMORY_FRONTMATTER_EXAMPLE,
        WHEN_TO_ACCESS_SECTION,
        TRUSTING_RECALL_SECTION,
    ]
    return "\n\n".join(s for s in sections if s)
