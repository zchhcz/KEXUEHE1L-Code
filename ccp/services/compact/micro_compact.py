"""MicroCompact:清除旧工具输出内容,保留消息结构。对应原版 src/services/compact/microCompact.ts。

白名单:Read / Bash / Grep / Glob(对应原版 toolResultIsRemovable)。
不清当前轮结果;不动非白名单 tool_result;保留消息结构与 tool_result/tool_use 配对。
触发:token 接近阈值 / 时间间隔(距上次 query >= 60min,保留近 5 个)。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ccp.constants.tools import (
    BASH_TOOL_NAME,
    FILE_EDIT_TOOL_NAME,
    FILE_READ_TOOL_NAME,
    FILE_WRITE_TOOL_NAME,
    GLOB_TOOL_NAME,
    GREP_TOOL_NAME,
    POWERSHELL_TOOL_NAME,
    WEB_FETCH_TOOL_NAME,
    WEB_SEARCH_TOOL_NAME,
)
from ccp.session.messages import Message

# 可被微压缩清除 tool_result 的工具白名单
# CMP-9 修复:原仅 Read/Bash/Grep/Glob,遗漏 Edit/Write/WebFetch/WebSearch/PowerShell
# (其 tool_result 同样可很大且旧值可弃)
MICROCOMPACTABLE_TOOLS = {
    FILE_READ_TOOL_NAME,
    FILE_EDIT_TOOL_NAME,
    FILE_WRITE_TOOL_NAME,
    BASH_TOOL_NAME,
    GREP_TOOL_NAME,
    GLOB_TOOL_NAME,
    WEB_FETCH_TOOL_NAME,
    WEB_SEARCH_TOOL_NAME,
    POWERSHELL_TOOL_NAME,
}

MC_CLEARED_MESSAGE = "[tool result cleared by microcompact to save context]"

# 时间触发阈值(分钟)
TIME_BASED_GAP_MINUTES = 60
TIME_BASED_KEEP_RECENT = 5

# 模块级:上次 query 时间戳(时间触发用,对应原版 microcompact state)
_last_query_ts: float | None = None


def update_last_query_ts() -> None:
    """每轮 query 更新时间戳(供时间触发判定)。"""
    global _last_query_ts
    _last_query_ts = time.time()


def reset_last_query_ts() -> None:
    """压缩后重置(对应原版 resetMicrocompactState)。"""
    global _last_query_ts
    _last_query_ts = None


@dataclass
class MicrocompactResult:
    messages: list[Message]
    cleared_tool_use_ids: list[str] = field(default_factory=list)


def _build_tool_use_map(messages: list[Message]) -> dict[str, str]:
    """tool_use_id -> tool_name(从 assistant 消息收集)。"""
    mapping: dict[str, str] = {}
    for msg in messages:
        if msg.type != "assistant":
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            continue
        for block in content:
            if _block_type(block) == "tool_use":
                mapping[_block_get(block, "id", "")] = _block_get(block, "name", "")
    return mapping


def _block_type(block) -> str | None:
    """取 block 的 type(dict 或 dataclass)。"""
    if isinstance(block, dict):
        return block.get("type")
    return getattr(block, "type", None)


def _block_get(block, key, default=None):
    if isinstance(block, dict):
        return block.get(key, default)
    return getattr(block, key, default)


def microcompact_messages(messages: list[Message], tool_use_context: Any = None,
                          query_source: str | None = None, *,
                          token_usage: int | None = None, threshold: int | None = None,
                          last_query_ts: float | None = None) -> MicrocompactResult:
    """微压缩消息。对应原版 microcompactMessages。

    清除白名单工具的旧 tool_result 内容(保留结构),返回新消息列表。
    """
    if not messages:
        return MicrocompactResult(messages=list(messages))

    # 判定是否触发
    should_run = False
    keep_recent = None
    if threshold is not None and token_usage is not None and token_usage >= threshold:
        should_run = True
        # CMP-2 修复:阈值触发分支原不设 keep_recent -> 下面 keep_recent is None 跳过
        # 保留,导致白名单 tool_result 全清(含当前轮),破坏 agent 循环。设保留近 N 个
        keep_recent = TIME_BASED_KEEP_RECENT
    # 时间触发:query.py 调 update_last_query_ts() 维护模块全局,但调本函数时不传
    # last_query_ts 参数(见 Problem.md Q5/CMP-1)。此处回落到模块全局,使 60min 间隔
    # 触发真正生效。(多 agent 并发串扰见 CMP-13,需 per-engine 隔离,后续再修。)
    if last_query_ts is None:
        last_query_ts = _last_query_ts
    if last_query_ts is not None and (time.time() - last_query_ts) >= TIME_BASED_GAP_MINUTES * 60:
        should_run = True
        keep_recent = TIME_BASED_KEEP_RECENT

    if not should_run:
        return MicrocompactResult(messages=list(messages))

    tool_use_map = _build_tool_use_map(messages)

    # 收集可清除的 tool_use_id(白名单工具),时间触发时保留最近 keep_recent 个
    clearable_ids: list[str] = []
    for msg in messages:
        if msg.type != "user":
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            continue
        for block in content:
            if _block_type(block) == "tool_result":
                tuid = _block_get(block, "tool_use_id", "")
                # CMP-25 修复:跳过已清除的 tool_result(幂等但避免重复替换/浪费)
                if _block_get(block, "content", None) == MC_CLEARED_MESSAGE:
                    continue
                tool_name = tool_use_map.get(tuid, "")
                if tool_name in MICROCOMPACTABLE_TOOLS:
                    clearable_ids.append(tuid)

    if keep_recent is not None and keep_recent > 0 and len(clearable_ids) > keep_recent:
        clearable_ids = clearable_ids[:-keep_recent]

    clear_set = set(clearable_ids)
    if not clear_set:
        return MicrocompactResult(messages=list(messages))

    # 重建消息:替换被清除 tool_result 的 content(保留结构)
    new_messages: list[Message] = []
    for msg in messages:
        if msg.type != "user":
            new_messages.append(msg)
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            new_messages.append(msg)
            continue
        new_content = []
        changed = False
        for block in content:
            if (_block_type(block) == "tool_result"
                    and _block_get(block, "tool_use_id", "") in clear_set):
                # 替换为 dict 形式(保留 tool_use_id / is_error,content 清为清除标记)
                nb = {
                    "type": "tool_result",
                    "tool_use_id": _block_get(block, "tool_use_id", ""),
                    "content": MC_CLEARED_MESSAGE,
                }
                if _block_get(block, "is_error", False):
                    nb["is_error"] = True
                new_content.append(nb)
                changed = True
            else:
                new_content.append(block)
        if changed:
            # 浅拷贝消息,替换 message.content
            import copy
            new_msg = copy.copy(msg)
            new_msg.message = dict(msg.message)
            new_msg.message["content"] = new_content
            new_messages.append(new_msg)
        else:
            new_messages.append(msg)

    return MicrocompactResult(messages=new_messages, cleared_tool_use_ids=list(clear_set))
