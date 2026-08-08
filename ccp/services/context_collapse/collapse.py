"""Context Collapse 主逻辑。对应原版 src/services/contextCollapse/index.ts。

原版在本逆向版是 stub;按其接口 + query.ts 集成点实现真实版:
- apply_collapses_if_needed:token 接近阈值时,取最旧若干 API 轮,调小模型生成颗粒化摘要,stage collapse。
- recover_from_overflow:commit 所有 staged(drain),返回 project_view。对应原版「413 时 drain」。
- is_withheld_prompt_to_long:collapse owns 恢复时截留 PTL 错误。
- is_context_collapse_enabled:gate(env KEXUEHE1L_CONTEXT_COLLAPSE / settings)。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from ccp.session.messages import Message
from ccp.services.context_collapse.store import CollapseStore, CollapseStats

# CMP-13 修复:_STORE 原为模块级单例,父子 agent 同进程共享同一 store,
# 子 agent(agent:*)的 staged collapse 会进父线程 store(污染统计 + 父 project_view 误触)。
# 改为按 query_source 分桶:主线程(None/repl_main_thread/sdk)用主 store,
# 子 agent(agent:*)用独立 store。子 agent 的 span_uuids 全局唯一,父 project_view 本就
# 找不到(不误替换),分桶后彻底隔离 + 消除内存累积。
_STORES: dict[str, CollapseStore] = {}
_ENABLED = False
_SUBSCRIBERS: list = []
_MAIN_STORE_KEY = "__main__"


def _store_key(query_source: str | None) -> str:
    """主线程(None/repl_main_thread/sdk)归主 store;子 agent(agent:*)独立分桶。"""
    if query_source and query_source.startswith("agent:"):
        return query_source
    return _MAIN_STORE_KEY


def _get_store(query_source: str | None) -> CollapseStore:
    """取(惰性创建)对应 query_source 的 store。新建时按当前 _ENABLED 启用。"""
    key = _store_key(query_source)
    s = _STORES.get(key)
    if s is None:
        s = CollapseStore()
        if _ENABLED:
            s.enable()
        _STORES[key] = s
    return s


def is_context_collapse_enabled() -> bool:
    """对应原版 isContextCollapseEnabled。"""
    return _ENABLED


def init_context_collapse() -> None:
    """对应原版 initContextCollapse。"""
    global _ENABLED
    _ENABLED = True
    _get_store(None).enable()


def reset_context_collapse() -> None:
    """对应原版 resetContextCollapse。

    仅主线程经 post_compact_cleanup 的 _is_main_thread_compact 守卫调用(防子 agent 清父状态)。
    主线程 reset 清所有 store(含子 agent 残留 staged),全量重置。
    """
    global _ENABLED
    _ENABLED = False
    for s in _STORES.values():
        s.reset()


def get_stats() -> CollapseStats:
    """对应原版 getStats(取主线程 store 统计)。"""
    return _get_store(None).get_stats()


def subscribe(callback) -> None:
    """订阅 collapse 变化。对应原版 subscribe。"""
    _SUBSCRIBERS.append(callback)


def _notify() -> None:
    for cb in list(_SUBSCRIBERS):
        try:
            cb()
        except Exception:
            pass


@dataclass
class CollapseResult:
    messages: list[Message] = field(default_factory=list)


@dataclass
class DrainResult:
    committed: int = 0
    messages: list[Message] = field(default_factory=list)


async def apply_collapses_if_needed(messages: list[Message], tool_use_context: Any = None,
                                    query_source: str | None = None) -> CollapseResult:
    """对应原版 applyCollapsesIfNeeded。

    token 接近阈值时,取最旧若干 API 轮,调小模型生成颗粒化摘要,stage collapse,投影。
    """
    if not is_context_collapse_enabled():
        return CollapseResult(messages=list(messages))
    # token 接近阈值判定
    from ccp.services.compact.auto_compact import get_auto_compact_threshold, is_auto_compact_enabled
    from ccp.services.compact.token_estimation import estimate_message_tokens
    if not is_auto_compact_enabled():
        return CollapseResult(messages=list(messages))
    threshold = get_auto_compact_threshold(_effective_model(tool_use_context))
    cur = estimate_message_tokens(messages)
    if cur < threshold:
        return CollapseResult(messages=list(messages))

    # 取最旧若干 API 轮(不超过总消息的 1/3),生成摘要,stage collapse
    from ccp.services.compact.grouping import group_messages_by_api_round
    groups = group_messages_by_api_round(messages)
    if len(groups) < 4:
        return CollapseResult(messages=list(messages))
    n_stage = max(1, len(groups) // 3)
    to_collapse_groups = groups[:n_stage]
    span_uuids: list[str] = [m.uuid for g in to_collapse_groups for m in g]
    summary = await _generate_collapse_summary(to_collapse_groups, tool_use_context)
    if summary:
        _get_store(query_source).stage_collapse(span_uuids, summary)
        _notify()
    # 投影(staged 不投影,仅 committed;此处不立即 commit)
    return CollapseResult(messages=list(messages))


def recover_from_overflow(messages: list[Message], query_source: str | None = None) -> DrainResult:
    """对应原版 recoverFromOverflow。

    413 时:commit 所有 staged collapses(drain),返回 project_view。
    committed > 0 表示已 drain,调用方应重试。
    CMP-13:按 query_source 取独立 store commit/project(子 agent drain 自己的 staged)。
    """
    if not is_context_collapse_enabled():
        return DrainResult(committed=0, messages=list(messages))
    store = _get_store(query_source)
    committed = store.commit_staged()
    _notify()
    projected = store.project_view(messages)
    return DrainResult(committed=committed, messages=projected)


def is_withheld_prompt_too_long(message: Message | None,
                                is_ptl_fn=None, query_source: str | None = None) -> bool:
    """对应原版 isWithheldPromptTooLong。

    collapse owns 恢复时,若消息是 PTL 错误且 collapse 启用 -> 截留(交给 drain 恢复)。
    """
    if not is_context_collapse_enabled():
        return False
    if message is None:
        return False
    if not getattr(message, "is_api_error_message", False):
        return False
    if is_ptl_fn is None:
        from ccp.api.errors import is_prompt_too_long_error
        return is_prompt_too_long_error(RuntimeError(str(message.api_content())))
    return bool(is_ptl_fn(message))


async def _generate_collapse_summary(groups: list[list[Message]], tool_use_context: Any) -> str:
    """调小模型为消息段生成颗粒化摘要。"""
    if tool_use_context is None or not groups:
        return ""
    client_config = getattr(tool_use_context, "client_config", None)
    if client_config is None:
        return ""
    # 构造简要摘要 prompt
    import json
    flat: list[Message] = [m for g in groups for m in g]
    # 简化:用文本拼接
    parts: list[str] = []
    for m in flat:
        content = m.api_content()
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for b in content:
                btype = b.get("type") if isinstance(b, dict) else getattr(b, "type", None)
                if btype == "text":
                    txt = b.get("text", "") if isinstance(b, dict) else getattr(b, "text", "")
                    parts.append(txt)
    joined = "\n".join(parts)[:4000]  # 限制长度
    prompt = f"Summarize this conversation segment concisely (key actions, files, decisions):\n\n{joined}"
    try:
        from ccp.api import claude as api
        from ccp.session.messages import make_user_message
        from ccp.utils.model import HAIKU_45
        summary_request = make_user_message(prompt)
        text_parts: list[str] = []
        async for event in api.query_model_with_streaming(
            client_config=client_config,
            messages=[summary_request],
            system_prompt=["You are a concise summarizer."],
            thinking_config={"type": "disabled"},
            tools=(),
            model=HAIKU_45,
            options={"isAgenticQuery": False},
            max_output_tokens_override=2000,
            enable_prompt_caching=False,
        ):
            if event.get("type") == "content_block_delta":
                delta = event.get("delta", {})
                if delta.get("type") == "text_delta":
                    text_parts.append(delta.get("text", ""))
        return "".join(text_parts)
    except Exception:
        return ""


def _effective_model(tool_use_context: Any) -> str:
    if tool_use_context is not None:
        m = getattr(tool_use_context, "main_loop_model", None)
        if m:
            return m
    from ccp.utils.model import get_main_loop_model
    return get_main_loop_model()
