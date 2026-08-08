"""autoDream 整合提示词。对应原版 src/services/autoDream/consolidationPrompt.ts。"""

from __future__ import annotations

_DIR_EXISTS_GUIDANCE = (
    "This directory already exists - write to it directly with the Write tool "
    "(do not run mkdir or check for its existence)."
)


def build_consolidation_prompt(memory_root: str, transcript_dir: str, extra: str = "") -> str:
    """对应原版 buildConsolidationPrompt。4 阶段:Orient/Gather/Consolidate/Prune。"""
    return (
        "# Dream: Memory Consolidation\n\n"
        "You are performing a dream - a reflective pass over your memory files. Synthesize what "
        "you've learned recently into durable, well-organized memories so that future sessions can "
        "orient quickly.\n\n"
        f"Memory directory: `{memory_root}`\n"
        f"{_DIR_EXISTS_GUIDANCE}\n\n"
        f"Session transcripts: `{transcript_dir}` (large JSONL files - grep narrowly, don't read "
        "whole files)\n\n"
        "---\n\n"
        "## Phase 1 - Orient\n\n"
        "- `ls` the memory directory to see what already exists\n"
        "- Read `MEMORY.md` to understand the current index\n"
        "- Skim existing topic files so you improve them rather than creating duplicates\n"
        "- If `logs/` or `sessions/` subdirectories exist, review recent entries there\n\n"
        "## Phase 2 - Gather recent signal\n\n"
        "Look for new information worth persisting. Sources in rough priority order:\n\n"
        "1. **Existing memories that drifted** - facts that contradict something you see in the "
        "codebase now\n"
        "2. **Transcript search** - if you need specific context, grep the JSONL transcripts for "
        "narrow terms:\n"
        f'   `grep -rn "<narrow term>" {transcript_dir}/ --include="*.jsonl" | tail -50`\n\n'
        "Don't exhaustively read transcripts. Look only for things you already suspect matter.\n\n"
        "## Phase 3 - Consolidate\n\n"
        "For each thing worth remembering, write or update a memory file at the top level of the "
        "memory directory. Use the memory file format and type conventions from your system "
        "prompt's auto-memory section - it's the source of truth for what to save, how to structure "
        "it, and what NOT to save.\n\n"
        "Focus on:\n"
        "- Merging new signal into existing topic files rather than creating near-duplicates\n"
        "- Converting relative dates (\"yesterday\", \"last week\") to absolute dates so they remain "
        "interpretable after time passes\n"
        "- Deleting contradicted facts - if today's investigation disproves an old memory, fix it "
        "at the source\n\n"
        "## Phase 4 - Prune and index\n\n"
        "Update `MEMORY.md` so it stays under 200 lines AND under ~25KB. It's an **index**, not a "
        "dump - each entry should be one line under ~150 characters: `- [Title](file.md) - one-line "
        "hook`. Never write memory content directly into it.\n\n"
        "- Remove pointers to memories that are now stale, wrong, or superseded\n"
        "- Demote verbose entries: if an index line is over ~200 chars, it's carrying content that "
        "belongs in the topic file - shorten the line, move the detail\n"
        "- Add pointers to newly important memories\n"
        "- Resolve contradictions - if two files disagree, fix the wrong one\n\n"
        "---\n\n"
        "Return a brief summary of what you consolidated, updated, or pruned. If nothing changed "
        "(memories are already tight), say so.\n"
        "## Additional context\n\n"
        f"{extra}"
    )


def build_dream_command_prompt(cwd: str) -> str:
    """/dream 手动命令:盖锁 + 返回整合提示词(主循环跑,全工具)。"""
    from ccp.services.memdir.paths import get_auto_mem_path
    from ccp.session.storage import _claude_home, _encode_cwd
    from ccp.services.auto_dream.consolidation_lock import record_consolidation

    memory_root = get_auto_mem_path(cwd)
    transcript_dir = str(_claude_home() / "projects" / _encode_cwd(cwd))
    try:
        record_consolidation(memory_root)
    except Exception:
        pass
    return build_consolidation_prompt(memory_root, transcript_dir)
