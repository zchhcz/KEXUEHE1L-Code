"""压缩后重新注入。对应原版 src/services/compact/compact.ts::createPostCompactFileAttachments。

恢复最近读取的文件(5 文件 / 每文件 5K token / 总预算 50K)+ 已调用技能重声明。
从消息历史扫 Read tool_use 取最近 file_path(原版用 readFileState,此处用消息近似)。
"""

from __future__ import annotations

from typing import Any

from ccp.constants.tools import FILE_READ_TOOL_NAME, SKILL_TOOL_NAME
from ccp.session.messages import Message, make_user_message
from ccp.services.compact.token_estimation import rough_token_count

POST_COMPACT_MAX_FILES_TO_RESTORE = 5
POST_COMPACT_TOKEN_BUDGET = 50_000
POST_COMPACT_MAX_TOKENS_PER_FILE = 5_000
POST_COMPACT_SKILLS_TOKEN_BUDGET = 25_000
POST_COMPACT_MAX_TOKENS_PER_SKILL = 5_000


def _btype(b) -> str | None:
    """取 block 的 type(dict 或 dataclass)。与 micro_compact._block_type 一致:
    内存消息 block 为 ToolUseBlock/ToolResultBlock dataclass,JSONL load 的为 dict,
    两者都要支持(否则 dict-only 检查对 dataclass 恒 False)。"""
    if isinstance(b, dict):
        return b.get("type")
    return getattr(b, "type", None)


def _bget(b, key, default=None):
    """取 block 字段(dict 或 dataclass)。"""
    if isinstance(b, dict):
        return b.get(key, default)
    return getattr(b, key, default)


def _recently_read_files(messages: list[Message]) -> list[str]:
    """从消息历史扫 Read tool_use 取 file_path(最近在前)。"""
    paths: list[str] = []
    seen: set[str] = set()
    for msg in reversed(messages):
        if msg.type != "assistant":
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            continue
        for block in content:
            if _btype(block) == "tool_use" \
                    and _bget(block, "name") == FILE_READ_TOOL_NAME:
                inp = _bget(block, "input") or {}
                fp = inp.get("file_path") if isinstance(inp, dict) else getattr(inp, "file_path", None)
                if fp and fp not in seen:
                    seen.add(fp)
                    paths.append(fp)
    return paths


def _is_skip_file(path: str, cwd: str | None = None) -> bool:
    """跳过 CLAUDE.md / plan 文件(对应原版 shouldExcludeFromPostCompactRestore)。

    CMP-16 修复:原仅按文件名粗略匹配("claude.md" / "plan" 子串),漏
    CLAUDE.local.md / .claude/CLAUDE.md;且 "plan" 子串过宽(误匹配 plant.md /
    explanation.md)。改为归一化全路径精确排除 memory 文件 + plan 文件名近似。
    """
    import os
    full = os.path.expanduser(path)
    if not os.path.isabs(full):
        full = os.path.join(cwd or os.getcwd(), full)
    norm = os.path.normpath(full).replace("\\", "/").lower()
    name = norm.split("/")[-1]
    # 1. CLAUDE.md / CLAUDE.local.md(覆盖 User/Project/Local memory)
    if name in ("claude.md", "claude.local.md"):
        return True
    # 2. .claude/CLAUDE.md(子目录 memory)
    if norm.endswith("/.claude/claude.md"):
        return True
    # 3. plan 文件(原版按 agentId 精确路径;此处无 agentId,用文件名近似:
    #    plan.md / plan-*.md,避免误匹配 plant.md / explanation.md)
    if name == "plan.md" or (name.startswith("plan-") and name.endswith(".md")):
        return True
    return False


def create_post_compact_file_attachments(messages: list[Message], cwd: str,
                                          preserved_messages: list[Message] | None = None) -> list[Message]:
    """重新注入最近读取的文件。对应原版 createPostCompactFileAttachments。

    CMP-15 修复:增 preserved_messages 参数(对应原版第四参数),过滤已在保留段
    中的 Read 路径,避免重注入已保留文件浪费最多 25K token。
    """
    import os
    # CMP-15:收集 preserved_messages 中已读的文件路径(已在 messages 中,无需重注入)
    preserved_paths: set[str] = set()
    if preserved_messages:
        for path in _recently_read_files(preserved_messages):
            norm = os.path.normpath(os.path.expanduser(path)).replace("\\", "/").lower()
            preserved_paths.add(norm)

    attachments: list[Message] = []
    total = 0
    for path in _recently_read_files(messages)[:POST_COMPACT_MAX_FILES_TO_RESTORE]:
        if _is_skip_file(path, cwd):
            continue
        # CMP-15:跳过已在 preserved_messages 中的路径
        norm = os.path.normpath(os.path.expanduser(path)).replace("\\", "/").lower()
        if norm in preserved_paths:
            continue
        try:
            full = os.path.expanduser(path)
            if not os.path.isabs(full):
                full = os.path.join(cwd, full)
            if not os.path.isfile(full):
                continue
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception:
            continue
        # 按 token 截断到每文件上限
        max_chars = POST_COMPACT_MAX_TOKENS_PER_FILE * 4  # 粗略 4 char/token
        if len(content) > max_chars:
            content = content[:max_chars] + "\n[... truncated for length ...]"
        tokens = rough_token_count(content)
        if total + tokens > POST_COMPACT_TOKEN_BUDGET:
            break
        total += tokens
        attachments.append(make_user_message(
            f"<system-reminder>\nFile recently read ({path}):\n\n{content}\n</system-reminder>"
        ))
    return attachments


def create_skill_attachment(messages: list[Message]) -> Message | None:
    """重新声明已调用技能(对应原版 createSkillAttachmentIfNeeded)。"""
    invoked: list[str] = []
    seen: set[str] = set()
    total = 0
    for msg in reversed(messages):
        if msg.type != "assistant":
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            continue
        for block in content:
            if _btype(block) == "tool_use" \
                    and _bget(block, "name") == SKILL_TOOL_NAME:
                inp = _bget(block, "input") or {}
                skill = inp.get("skill") if isinstance(inp, dict) else getattr(inp, "skill", None)
                if skill and skill not in seen:
                    seen.add(skill)
                    invoked.append(skill)
                    total += rough_token_count(skill)
                    if total > POST_COMPACT_SKILLS_TOKEN_BUDGET:
                        break
    if not invoked:
        return None
    return make_user_message(
        f"<system-reminder>\nPreviously invoked skills: {', '.join(invoked)}\n</system-reminder>"
    )
