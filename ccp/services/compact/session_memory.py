"""Session Memory:后台维护的 markdown 笔记文件。对应原版 src/services/SessionMemory/sessionMemory.ts。

存储路径 ~/.claude/projects/<encoded-cwd>/session_memory.md(与 transcript 同目录)。
抽取:阈值触发(初始化 >=10K token;更新 >=5K token 且 >=3 tool 调用)后用 forked subagent 更新。
gate:env ENABLE_KEXUEHE1L_SM_COMPACT(默认关,对应 GrowthBook tengu_session_memory)。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ccp.session.messages import Message
from ccp.services.compact.token_estimation import estimate_message_tokens

# 配置(对应原版 DEFAULT_SESSION_MEMORY_CONFIG)
MINIMUM_MESSAGE_TOKENS_TO_INIT = 10_000
MINIMUM_TOKENS_BETWEEN_UPDATE = 5_000
TOOL_CALLS_BETWEEN_UPDATES = 3

SESSION_MEMORY_TEMPLATE = """# Session Memory

## Session Title
(working title for this session)

## Current State
(what's happening right now)

## Task specification
(what the user is trying to accomplish)

## Files and Functions
(key files touched and their roles)

## Errors & Corrections
(mistakes made and fixes applied)

## Decisions & Tradeoffs
(important decisions and their rationale)
"""


def get_session_memory_dir(cwd: str) -> Path:
    """session memory 目录(与 transcript 同)。对应原版 getSessionMemoryDir。"""
    import hashlib
    encoded = hashlib.sha256(cwd.encode("utf-8")).hexdigest()[:16]
    # 与 session/storage.py 的编码对齐(用 cwd 的安全形式)
    safe = cwd.replace("\\", "/").replace("/", "-").strip("-")
    return Path.home() / ".claude" / "projects" / f"{safe}-{encoded}"


def get_session_memory_path(cwd: str) -> Path:
    return get_session_memory_dir(cwd) / "session_memory.md"


def setup_session_memory_file(cwd: str) -> str:
    """确保 session memory 文件存在;新建则写模板。对应原版 setupSessionMemoryFile。"""
    d = get_session_memory_dir(cwd)
    d.mkdir(parents=True, exist_ok=True)
    path = get_session_memory_path(cwd)
    if not path.exists():
        path.write_text(SESSION_MEMORY_TEMPLATE, encoding="utf-8")
    return str(path)


def load_session_memory(cwd: str) -> str:
    """读取 session memory 内容(不存在则空)。"""
    path = get_session_memory_path(cwd)
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def is_session_memory_empty(content: str) -> bool:
    """是否仍为模板(未填充)。对应原版 session memory 空判定。"""
    if not content.strip():
        return True
    # 模板的各节标题后无实质内容
    stripped = content.replace(SESSION_MEMORY_TEMPLATE, "")
    # 去掉所有节标题行 + 括号占位
    import re
    no_headers = re.sub(r"^#.*$", "", stripped, flags=re.MULTILINE)
    no_placeholders = re.sub(r"\(.*?\)", "", no_headers)
    return not no_placeholders.strip()


def _btype(b) -> str | None:
    """取 block 的 type(dict 或 dataclass)。与 micro_compact._block_type 一致:
    运行时内存消息 block 为 ToolUseBlock/ToolResultBlock dataclass,从 JSONL load
    回来的为 dict,两者都要支持(否则 dict-only 检查对 dataclass 恒 False)。"""
    if isinstance(b, dict):
        return b.get("type")
    return getattr(b, "type", None)


def count_tool_calls_since(messages: list[Message], since_index: int) -> int:
    """统计 since_index 之后的 tool_use 数。对应原版 countToolCallsSince。"""
    count = 0
    for msg in messages[since_index:]:
        if msg.type != "assistant":
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            continue
        for block in content:
            if _btype(block) == "tool_use":
                count += 1
    return count


def _last_assistant_has_tool_calls(messages: list[Message]) -> bool:
    """最后一条 assistant 消息是否含 tool_use(对应原版 hasToolCallsInLastTurn)。"""
    for msg in reversed(messages):
        if msg.type != "assistant":
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            return False
        for block in content:
            if _btype(block) == "tool_use":
                return True
        return False
    return False


def should_extract_memory(messages: list[Message], current_tokens: int,
                          last_extraction_tokens: int, has_init: bool,
                          last_memory_msg_index: int = 0) -> bool:
    """是否触发抽取。对应原版 shouldExtractMemory。

    CMP-17 修复:原 `tool_calls == 0`(总 tool_calls 为 0)误判;原版
    `!hasToolCallsInLastTurn` 检查最后一条 assistant 是否无 tool_use(自然对话断点)。
    改为检查最后一条 assistant 是否含 tool_use。
    """
    if not has_init:
        return current_tokens >= MINIMUM_MESSAGE_TOKENS_TO_INIT
    tokens_met = (current_tokens - last_extraction_tokens) >= MINIMUM_TOKENS_BETWEEN_UPDATE
    tool_calls = count_tool_calls_since(messages, last_memory_msg_index)
    tool_calls_met = tool_calls >= TOOL_CALLS_BETWEEN_UPDATES
    # CMP-17:原版检查最后一条 assistant 是否无 tool_use(自然对话断点),非总 tool_calls 为 0
    last_turn_no_tool_calls = not _last_assistant_has_tool_calls(messages)
    # 始终要求 token 阈值;tool_calls 达标 或 最后一条 assistant 无 tool_call(自然断点)
    return tokens_met and (tool_calls_met or last_turn_no_tool_calls)


async def extract_session_memory(messages: list[Message], *, cwd: str,
                                 agent_runner: Any | None = None,
                                 current_memory: str | None = None) -> str | None:
    """抽取/更新 session memory。对应原版 extractSessionMemory。

    用 forked subagent(agent_runner)调模型更新 markdown 文件。
    agent_runner 为空则跳过(仅保证文件存在)。
    """
    path = setup_session_memory_file(cwd)
    memory = current_memory if current_memory is not None else load_session_memory(cwd)
    if agent_runner is None:
        return memory
    prompt = (
        f"Update the session memory markdown file at {path} with notes about the current "
        f"conversation. Current memory content:\n\n{memory}\n\n"
        "Read the conversation and update each section (Session Title, Current State, Task "
        "specification, Files and Functions, Errors & Corrections, Decisions & Tradeoffs). "
        "Only use the Edit tool on this exact file. Keep it concise."
    )
    try:
        report = await agent_runner(prompt=prompt, model="haiku", run_in_background=False)
    except Exception:
        return memory
    # subagent 通过 Edit 工具已更新文件;重新读取
    return load_session_memory(cwd)


def init_session_memory(cwd: str) -> None:
    """初始化(确保文件存在)。对应原版 initSessionMemory。"""
    setup_session_memory_file(cwd)
