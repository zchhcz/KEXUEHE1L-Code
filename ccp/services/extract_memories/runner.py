"""extractMemories 运行器 + 触发门控。对应原版 src/services/extractMemories/extractMemories.ts。"""

from __future__ import annotations

import os
from typing import Any

from ccp.services.extract_memories.can_use_tool import create_auto_mem_can_use_tool
from ccp.services.extract_memories.prompts import build_extract_prompt
from ccp.services.memdir.paths import get_auto_mem_path, is_auto_memory_enabled
from ccp.services.memdir.scan import format_memory_manifest, scan_memory_files

# extractMemories 受限工具白名单
_EXTRACT_ALLOWED_TOOLS = ["Read", "Grep", "Glob", "Bash", "Edit", "Write"]
_EXTRACT_MAX_TURNS = 5

# P5-10:并发去重。fire-and-forget 每轮触发,若上一轮仍在跑则跳过,避免 N 个
# forked agent 并发竞争同一 memory 文件(写冲突/重复写入)。
_extract_in_progress: bool = False


def is_poor_mode() -> bool:
    """Poor Mode:关闭记忆提取 + 键入建议,减少并发请求。"""
    return os.environ.get("KEXUEHE1L_POOR_MODE", "").lower() in ("1", "true", "yes", "on")


def should_extract(*, is_subagent: bool = False, is_non_interactive: bool = False) -> bool:
    """触发门控。对应原版 executeExtractMemoriesImpl 的前置检查。"""
    if is_subagent:
        return False
    if not is_auto_memory_enabled():
        return False
    if os.environ.get("KEXUEHE1L_SIMPLE"):
        return False
    if is_poor_mode():
        return False
    # GrowthBook:tengu_passport_quail(extract 总开关);非交互需 tengu_slate_thimble
    from ccp.services.analytics.growthbook import get_feature_flag

    if not get_feature_flag("tengu_passport_quail", True):
        return False
    if is_non_interactive and not get_feature_flag("tengu_slate_thimble", False):
        return False
    return True


async def execute_extract_memories(
    context: Any,
    *,
    new_message_count: int = 10,
    skip_index: bool = False,
) -> None:
    """对应原版 executeExtractMemories。fire-and-forget forked agent。

    context: ToolUseContext(取 cwd / agent_runner / agent_id)。
    """
    global _extract_in_progress
    if not should_extract(is_subagent=bool(getattr(context, "agent_id", None))):
        return
    # P5-10:上一轮仍在跑则跳过(不去重会导致多 forked agent 并发写同一 memory)
    if _extract_in_progress:
        return
    runner = getattr(context, "agent_runner", None)
    if runner is None:
        return  # 无 forked agent 能力,best-effort 跳过
    cwd = getattr(context, "cwd", None) or os.getcwd()
    memory_dir = get_auto_mem_path(cwd)
    try:
        existing = format_memory_manifest(scan_memory_files(memory_dir))
    except Exception:
        existing = ""
    prompt = build_extract_prompt(new_message_count, existing, skip_index=skip_index)
    can_use = create_auto_mem_can_use_tool(memory_dir, cwd)
    _extract_in_progress = True
    try:
        await runner(
            prompt=prompt,
            subagent_type=None,
            model=None,
            run_in_background=False,
            parent_context=context,
            on_progress=None,
            allowed_tools=_EXTRACT_ALLOWED_TOOLS,
            can_use_tool=can_use,
            max_turns=_EXTRACT_MAX_TURNS,
        )
    except Exception:
        # best-effort:提取失败不影响主流程
        pass
    finally:
        _extract_in_progress = False
