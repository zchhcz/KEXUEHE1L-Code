"""Session Memory Compact:用已抽取的 session memory 做摘要。对应原版 sessionMemoryCompact.ts。

不调模型,直接读 session memory 文件作为摘要;保留近 10K-40K token 的消息。
"""

from __future__ import annotations

import os
from typing import Any

from ccp.session.messages import Message, make_user_message
from ccp.services.compact.compact import (
    CompactionResult,
    create_compact_boundary_message,
    annotate_boundary_with_preserved_segment,
)
from ccp.services.compact.prompt import get_compact_user_summary_message
from ccp.services.compact.session_memory import (
    get_session_memory_path,
    is_session_memory_empty,
    load_session_memory,
)
from ccp.services.compact.token_estimation import estimate_message_tokens

# 配置(对应原版 DEFAULT_SM_COMPACT_CONFIG)
MIN_TOKENS = 10_000
MIN_TEXT_BLOCK_MESSAGES = 5
MAX_TOKENS = 40_000
MAX_SECTION_LENGTH = 2000  # token


def should_use_session_memory_compaction() -> bool:
    """对应原版 shouldUseSessionMemoryCompaction。"""
    return bool(os.environ.get("ENABLE_KEXUEHE1L_SM_COMPACT"))


def calculate_messages_to_keep_index(messages: list[Message],
                                     last_summarized_index: int = -1) -> int:
    """计算保留起点索引。对应原版 calculateMessagesToKeepIndex。

    从 lastSummarizedIndex+1(或末尾)向前扩到满足 minTokens(10K) 且
    minTextBlockMessages(5),上限 maxTokens(40K)。不切 tool_use/tool_result 对。

    CMP-10:增 last_summarized_index 参数(对应原版 lastSummarizedIndex)。
    若 >= 0,从该索引+1 起算(只保留未摘要消息);否则从末尾起算(原行为)。
    """
    if not messages:
        return 0
    total = len(messages)
    # CMP-10:从 lastSummarizedIndex+1 起算,或从末尾(无前次摘要)
    idx = (last_summarized_index + 1) if last_summarized_index >= 0 else total
    # 先统计 [idx, total) 的 token / text_block_count
    tokens = 0
    text_block_count = 0
    for i in range(idx, total):
        msg = messages[i]
        tokens += estimate_message_tokens([msg])
        if msg.type in ("user", "assistant"):
            text_block_count += 1
    # 已满足 min 或已超 max -> 不扩
    if tokens >= MAX_TOKENS:
        return _adjust_to_preserve_pairs(messages, idx)
    if tokens >= MIN_TOKENS and text_block_count >= MIN_TEXT_BLOCK_MESSAGES:
        return _adjust_to_preserve_pairs(messages, idx)
    # 向前扩到满足 min 或撞 max
    # floor:最近一个 compact_boundary 之后(不跨摘要边界)
    floor = 0
    for i in range(idx - 1, -1, -1):
        if getattr(messages[i], "subtype", None) == "compact_boundary":
            floor = i + 1
            break
    while idx > floor:
        msg = messages[idx - 1]
        msg_tokens = estimate_message_tokens([msg])
        if tokens + msg_tokens > MAX_TOKENS:
            break
        tokens += msg_tokens
        if msg.type in ("user", "assistant"):
            text_block_count += 1
        idx -= 1
        if tokens >= MIN_TOKENS and text_block_count >= MIN_TEXT_BLOCK_MESSAGES:
            break
    # adjust_index_to_preserve_api_invariants:不切 tool_use/tool_result 对
    idx = _adjust_to_preserve_pairs(messages, idx)
    return idx


def _btype(b) -> str | None:
    """取 block 的 type(dict 或 dataclass)。与 micro_compact._block_type 一致。"""
    if isinstance(b, dict):
        return b.get("type")
    return getattr(b, "type", None)


def _bget(b, key, default=None):
    """取 block 字段(dict 或 dataclass)。与 micro_compact._block_get 一致。"""
    if isinstance(b, dict):
        return b.get(key, default)
    return getattr(b, key, default)


def _get_tool_result_ids(msg: Message) -> list[str]:
    """取消息中所有 tool_result 的 tool_use_id。"""
    content = msg.api_content()
    if not isinstance(content, list):
        return []
    ids: list[str] = []
    for b in content:
        if _btype(b) == "tool_result":
            tid = _bget(b, "tool_use_id", "")
            if tid:
                ids.append(tid)
    return ids


def _has_tool_use_with_ids(msg: Message, ids: set[str]) -> bool:
    """消息是否含指定 id 的 tool_use 块。"""
    if msg.type != "assistant":
        return False
    content = msg.api_content()
    if not isinstance(content, list):
        return False
    for b in content:
        if _btype(b) == "tool_use" and _bget(b, "id", "") in ids:
            return True
    return False


def _adjust_to_preserve_pairs(messages: list[Message], idx: int) -> int:
    """若 idx 处于一个 tool_use/tool_result 对中间,前移到对之前。

    CMP-6 修复:原仅检查 messages[idx] 单条是否含 tool_result,不收集 kept 范围
    全部 tool_result ID 反向找匹配 tool_use -> 孤立 tool_result 致 API 422。
    改按 TS 两步:收集 kept 范围所有 tool_result ID -> 找缺失 tool_use ->
    反向扫描含这些 tool_use 的 assistant;再处理 message.id 共享(thinking 块)。
    """
    if idx <= 0 or idx >= len(messages):
        return idx
    adjusted = idx

    # Step 1:tool_use/tool_result 配对
    # 收集 kept 范围 [adjusted, len) 全部 tool_result ID
    all_tool_result_ids: list[str] = []
    for i in range(adjusted, len(messages)):
        all_tool_result_ids.extend(_get_tool_result_ids(messages[i]))

    if all_tool_result_ids:
        # 收集 kept 范围已有的 tool_use ID
        tool_use_ids_in_kept: set[str] = set()
        for i in range(adjusted, len(messages)):
            msg = messages[i]
            if msg.type != "assistant":
                continue
            content = msg.api_content()
            if not isinstance(content, list):
                continue
            for b in content:
                if _btype(b) == "tool_use":
                    tid = _bget(b, "id", "")
                    if tid:
                        tool_use_ids_in_kept.add(tid)
        # 缺失 tool_use 的 tool_result ID
        needed = set(all_tool_result_ids) - tool_use_ids_in_kept
        # 反向扫描含这些 tool_use 的 assistant
        for i in range(adjusted - 1, -1, -1):
            if not needed:
                break
            if _has_tool_use_with_ids(messages[i], needed):
                adjusted = i
                # 移除已找到的
                content = messages[i].api_content()
                if isinstance(content, list):
                    for b in content:
                        if _btype(b) == "tool_use":
                            needed.discard(_bget(b, "id", ""))

    # Step 2:thinking 块 message.id 共享(streaming 分块)
    # 收集 kept 范围 assistant 的 message.id
    message_ids_in_kept: set[str] = set()
    for i in range(adjusted, len(messages)):
        msg = messages[i]
        if msg.type == "assistant":
            mid = msg.message.get("id")
            if mid:
                message_ids_in_kept.add(mid)
    # 反向扫描同 message.id 的 assistant(thinking 块需与 tool_use 块合并)
    for i in range(adjusted - 1, -1, -1):
        msg = messages[i]
        if (msg.type == "assistant" and msg.message.get("id")
                and msg.message.get("id") in message_ids_in_kept):
            adjusted = i

    return adjusted


def _truncate_session_memory(content: str) -> str:
    """截断每节到 MAX_SECTION_LENGTH*4 字符。对应原版 truncateSessionMemoryForCompact。"""
    sections = content.split("\n## ")
    out: list[str] = []
    for i, section in enumerate(sections):
        max_chars = MAX_SECTION_LENGTH * 4
        if len(section) > max_chars:
            section = section[:max_chars] + "\n[... section truncated for length ...]"
        if i > 0:
            section = "## " + section
        out.append(section)
    return "\n".join(out)


async def try_session_memory_compaction(messages: list[Message], *,
                                       agent_id: str | None = None,
                                       auto_compact_threshold: int | None = None,
                                       cwd: str | None = None) -> CompactionResult | None:
    """对应原版 trySessionMemoryCompaction。"""
    if not should_use_session_memory_compaction():
        return None
    import os
    cwd = cwd or os.getcwd()
    memory = load_session_memory(cwd)
    if is_session_memory_empty(memory):
        return None

    # CMP-10:查最近一条 is_compact_summary 消息索引(对应原版 lastSummarizedMessageId)。
    # 找到则从其后起算只保留未摘要消息;找不到则从末尾(原行为)。
    last_summarized_idx = -1
    for i, m in enumerate(messages):
        if getattr(m, "is_compact_summary", False):
            last_summarized_idx = i

    keep_idx = calculate_messages_to_keep_index(messages, last_summarized_idx)
    # CMP-11 修复:原 messages[keep_idx:] 不过滤压缩边界标记,保留段内会残留旧
    # compact_boundary 消息(干扰后续压缩/API)。过滤掉边界标记
    messages_to_keep = [
        m for m in messages[keep_idx:]
        if getattr(m, "subtype", None) != "compact_boundary"
    ]
    truncated = _truncate_session_memory(memory)
    transcript_path = str(get_session_memory_path(cwd))

    summary_msg = make_user_message(
        get_compact_user_summary_message(truncated, suppress_follow_up=True,
                                          transcript_path=transcript_path,
                                          recent_messages_preserved=True),
    )
    summary_msg.is_meta = True
    summary_msg.is_compact_summary = True
    summary_msg.is_visible_in_transcript_only = True

    # CMP-22:提取 preCompactDiscoveredTools(对应原版 extractDiscoveredToolNames)
    discovered_tools = _extract_discovered_tool_names(messages)
    boundary = create_compact_boundary_message("auto")
    if discovered_tools:
        boundary.compact_metadata = boundary.compact_metadata or {}
        boundary.compact_metadata["preCompactDiscoveredTools"] = discovered_tools

    # CMP-22-b:标注 preservedSegment 供 loader relink。suffix-preserving 场景
    # anchor=summary_msg(链中紧邻 keep[0] 之前的消息)。messages_to_keep 非空时
    # 写入 {headUuid, anchorUuid, tailUuid},loader 据此 patch head.parent=anchor。
    annotate_boundary_with_preserved_segment(
        boundary, summary_msg.uuid, messages_to_keep
    )

    result = CompactionResult(
        boundary_marker=boundary,
        summary_messages=[summary_msg],
        messages_to_keep=list(messages_to_keep),
    )

    # CMP-21:调 SessionStart hooks('compact')重注入 CLAUDE.md 等
    # (对应原版 processSessionStartHooks('compact',...))
    try:
        from ccp.services.hooks import execute_session_start_hooks
        from ccp.Tool import ToolUseContext
        ctx = ToolUseContext(cwd=cwd)
        hook_result = await execute_session_start_hooks(ctx, source="compact")
        if hook_result and hook_result.additional_contexts:
            for ctx_text in hook_result.additional_contexts:
                from ccp.session.messages import make_user_message as _mum
                hm = _mum(f"<system-reminder>\n{ctx_text}\n</system-reminder>")
                hm.is_meta = True
                result.hook_results.append(hm)
    except Exception:
        pass

    result.post_compact_token_count = estimate_message_tokens(
        [boundary] + result.summary_messages + result.hook_results + messages_to_keep
    )
    # 若压缩后仍超阈值 -> 回退传统 compact
    if auto_compact_threshold is not None and result.post_compact_token_count >= auto_compact_threshold:
        return None
    return result


def _extract_discovered_tool_names(messages: list[Message]) -> list[str]:
    """提取已发现的工具名(对应原版 extractDiscoveredToolNames)。

    CMP-22:扫描 messages 中所有 tool_use 的 name,去重后返回。
    压缩后 deferred tool schema 不保持时,模型可通过此元数据知道已发现工具。
    """
    seen: set[str] = set()
    out: list[str] = []
    for msg in messages:
        if msg.type != "assistant":
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            continue
        for b in content:
            if _btype(b) == "tool_use":
                name = _bget(b, "name", "")
                if name and name not in seen:
                    seen.add(name)
                    out.append(name)
    return out
