"""传统 API 摘要压缩。对应原版 src/services/compact/compact.ts。

compact_conversation:构建摘要 prompt -> 调模型(thinking disabled,max 20K output)
  -> PTL 重试(MAX_PTL_RETRIES=3,截断最旧分组)-> build CompactionResult -> build_post_compact_messages。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ccp.session.messages import Message, Usage, make_user_message, make_assistant_message, get_messages_after_compact_boundary
from ccp.services.compact.grouping import group_messages_by_api_round
from ccp.services.compact.prompt import get_compact_prompt, get_compact_user_summary_message
from ccp.services.compact.token_estimation import estimate_message_tokens

# 常量(对应原版)
COMPACT_MAX_OUTPUT_TOKENS = 20_000
MAX_PTL_RETRIES = 3
PROMPT_TOO_LONG_ERROR_MESSAGE = "Prompt is too long"
# CMP-4:PTL 重试时前插的 synthetic user marker(对应原版 PTL_RETRY_MARKER)
PTL_RETRY_MARKER = "[earlier conversation truncated for compaction retry]"

# CMP-18:API 错误前缀(对应原版 startsWithApiErrorPrefix 判定)
_API_ERROR_PREFIXES = ("api error:", "error:", "request failed")

# 摘要用系统提示
COMPACT_SYSTEM_PROMPT = "You are a helpful AI assistant tasked with summarizing conversations."


@dataclass
class CompactionResult:
    boundary_marker: Message
    summary_messages: list[Message]
    attachments: list[Message] = field(default_factory=list)
    messages_to_keep: list[Message] = field(default_factory=list)
    # CMP-21:SessionStart hooks 结果(SM compact 重注入 CLAUDE.md 等)
    hook_results: list[Message] = field(default_factory=list)
    user_display_message: str | None = None
    pre_compact_token_count: int | None = None
    post_compact_token_count: int | None = None
    compaction_usage: Usage | None = None


def create_compact_boundary_message(trigger: str, pre_tokens: int | None = None) -> Message:
    """压缩边界标记。对应原版 createCompactBoundaryMessage。"""
    return Message(
        type="system",
        subtype="compact_boundary",
        content="Conversation compacted",
        is_compact_summary=True,
        compact_metadata={"trigger": trigger, "preTokens": pre_tokens},
    )


def annotate_boundary_with_preserved_segment(
    boundary: Message,
    anchor_uuid: str,
    messages_to_keep: list[Message] | None,
) -> Message:
    """CMP-22-b:对应原版 annotateBoundaryWithPreservedSegment(compact.ts:373-391)。

    给压缩边界标注 relink 元数据,告诉 loader 哪段保留消息需 patch 链。保留消息
    在磁盘上保留原 parent_uuid(dedup-skip 不改),loader 用此元数据 patch:
    head.parent=anchor;anchor 其它子->tail。

    anchor_uuid = 在期望链中紧邻 keep[0] 之前的消息 uuid:
      - suffix-preserving(反应式/session-memory):最后一条摘要消息(summary_msg.uuid)
      - prefix-preserving(部分压缩):boundary 本身

    原地修改 boundary.compact_metadata 并返回 boundary(对应原版返回新对象语义;
    Python 端 compact_metadata 是 dict,直接改更省拷贝)。
    """
    keep = messages_to_keep or []
    if not keep:
        return boundary
    boundary.compact_metadata = dict(boundary.compact_metadata or {})
    boundary.compact_metadata["preservedSegment"] = {
        "headUuid": keep[0].uuid,
        "anchorUuid": anchor_uuid,
        "tailUuid": keep[-1].uuid,
    }
    return boundary


def _strip_images_from_messages(messages: list[Message]) -> list[Message]:
    """剥图片/document 块,替为 [image]/[document] 文本。对应原版 stripImagesFromMessages。

    CMP-8 修复:含多图会话压缩时,摘要 API 调用自身可能 PTL;图片对摘要无用却耗 ~2000 tok/张。
    也处理 tool_result 内嵌的 image/document 块。
    block 可能是 dict 或 ToolResultBlock dataclass(内存消息),两者都要支持。
    """
    import copy

    def _btype(b):
        if isinstance(b, dict):
            return b.get("type")
        return getattr(b, "type", None)

    def _bget(b, key, default=None):
        if isinstance(b, dict):
            return b.get(key, default)
        return getattr(b, key, default)

    out: list[Message] = []
    for msg in messages:
        if msg.type != "user":
            out.append(msg)
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            out.append(msg)
            continue
        has_media = False
        new_content = []
        for block in content:
            btype = _btype(block)
            if btype == "image":
                has_media = True
                new_content.append({"type": "text", "text": "[image]"})
            elif btype == "document":
                has_media = True
                new_content.append({"type": "text", "text": "[document]"})
            elif btype == "tool_result":
                tr_content = _bget(block, "content")
                if isinstance(tr_content, list):
                    tool_has_media = False
                    new_tool_content = []
                    for item in tr_content:
                        itype = _btype(item)
                        if itype == "image":
                            tool_has_media = True
                            new_tool_content.append({"type": "text", "text": "[image]"})
                        elif itype == "document":
                            tool_has_media = True
                            new_tool_content.append({"type": "text", "text": "[document]"})
                        else:
                            new_tool_content.append(item)
                    if tool_has_media:
                        has_media = True
                        nb = dict(block) if isinstance(block, dict) else copy.copy(block)
                        # 写回 content 字段(dict 直接赋值;dataclass 用 setattr)
                        if isinstance(nb, dict):
                            nb["content"] = new_tool_content
                        else:
                            nb.content = new_tool_content
                        new_content.append(nb)
                    else:
                        new_content.append(block)
                else:
                    new_content.append(block)
            else:
                new_content.append(block)
        if not has_media:
            out.append(msg)
            continue
        new_msg = copy.copy(msg)
        new_msg.message = dict(msg.message)
        new_msg.message["content"] = new_content
        out.append(new_msg)
    return out


async def stream_compact_summary(messages_to_summarize: list[Message], prompt: str, *,
                                 client_config: Any, model: str,
                                 max_output_tokens: int | None = None) -> tuple[str, Usage]:
    """调模型生成摘要。对应原版 streamCompactSummary(简化:不走 forked agent,直接流式)。

    返回 (summary_text, usage)。若模型返回 prompt-too-long,summary_text 以
    PROMPT_TOO_LONG_ERROR_MESSAGE 起始。

    CMP-8:调用前剥图片/document 块(对应原版 stripImagesFromMessages),避免
    摘要 API 调用自身 PTL(图片对摘要无用却耗 ~2000 tok/张)。
    CMP-20:PTL 错误文本中保留 token 数信息(如 "Prompt is too long: 1000 tokens"),
    供 get_prompt_too_long_token_gap 解析精确 gap。
    """
    from ccp.api import claude as api
    from ccp.utils.model import get_max_output_tokens_for_model

    # CMP-8:剥图片
    stripped = _strip_images_from_messages(messages_to_summarize)
    summary_request = make_user_message(prompt)
    effective_max = min(
        max_output_tokens or COMPACT_MAX_OUTPUT_TOKENS,
        get_max_output_tokens_for_model(model),
    )
    text_parts: list[str] = []
    usage = Usage()
    # CMP-20:firstParty 路径 HTTP 413 抛 APIError 而非 yield error 事件
    # (见 api/claude.py _query_anthropic 的 raise err),故下方 `elif etype=="error"`
    # 的 PTL 分支对 firstParty 不可达。此处包裹 try/except 把 PTL 异常转为 PTL
    # marker(含 token 数),使 compact_conversation 的 PTL 重试循环 + gap 解析生效。
    from ccp.api.errors import APIError, is_prompt_too_long_error
    try:
        async for event in api.query_model_with_streaming(
            client_config=client_config,
            messages=[*stripped, summary_request],
            system_prompt=[COMPACT_SYSTEM_PROMPT],
            thinking_config={"type": "disabled"},
            tools=(),
            model=model,
            options={"isAgenticQuery": False},
            max_output_tokens_override=effective_max,
            enable_prompt_caching=False,
        ):
            etype = event.get("type")
            if etype == "message_start":
                u = (event.get("message") or {}).get("usage", {})
                usage = Usage(
                    input_tokens=u.get("input_tokens", 0),
                    output_tokens=u.get("output_tokens", 0),
                )
            elif etype == "content_block_delta":
                delta = event.get("delta", {})
                if delta.get("type") == "text_delta":
                    text_parts.append(delta.get("text", ""))
            elif etype == "message_delta":
                u = event.get("usage", {})
                if u.get("output_tokens") is not None:
                    usage.output_tokens = u["output_tokens"]
            elif etype == "error":
                err = event.get("error", {})
                msg = err.get("message", "")
                if "prompt is too long" in msg.lower() or err.get("status") == 413:
                    # CMP-20:保留原始错误文本(含 token 数),供 gap 解析
                    return (PROMPT_TOO_LONG_ERROR_MESSAGE + ": " + msg) if msg else PROMPT_TOO_LONG_ERROR_MESSAGE, usage
                # 其他错误:返回空摘要
                return "", usage
    except APIError as e:
        if is_prompt_too_long_error(e):
            msg = getattr(e, "message", "") or str(e)
            return (PROMPT_TOO_LONG_ERROR_MESSAGE + ": " + msg) if msg else PROMPT_TOO_LONG_ERROR_MESSAGE, usage
        raise
    return "".join(text_parts), usage


def truncate_head_for_ptl_retry(messages: list[Message], token_gap: int | None = None) -> list[Message] | None:
    """PTL 重试:截断最旧分组。对应原版 truncateHeadForPTLRetry。

    按 API 轮分组,从最旧丢弃直到累计 token >= gap;不可解析 gap 丢 20%;至少留 1 组。
    若截断后首条是 assistant,前插 synthetic user marker。

    CMP-4:开头剥除上一轮插入的 PTL marker(否则 marker 自己成 group 0,20% fallback
    丢 marker 再加回,零进度)。
    CMP-5:不可截断时返回 None(对应原版 return null),调用方检查后 raise,
    避免以 PTL 错误文本作为会话摘要。
    """
    # CMP-4:剥前轮 PTL marker
    input_msgs = messages
    if messages:
        first = messages[0]
        if (first.type == "user" and getattr(first, "is_meta", False)
                and first.api_content() == PTL_RETRY_MARKER):
            input_msgs = messages[1:]
    groups = group_messages_by_api_round(input_msgs)
    if len(groups) <= 1:
        return None
    # 计算每组 token
    group_tokens = [estimate_message_tokens(g) for g in groups]
    if token_gap is None or token_gap <= 0:
        # 丢 20%
        drop = max(1, int(len(groups) * 0.2))
    else:
        # 丢最旧直到累计 >= gap
        cumulative = 0
        drop = 0
        for i, t in enumerate(group_tokens):
            if cumulative >= token_gap:
                break
            cumulative += t
            drop = i + 1
        drop = min(drop, len(groups) - 1)  # 至少留 1 组
    if drop < 1:
        return None
    kept = groups[drop:]
    flat: list[Message] = [m for g in kept for m in g]
    # 首条若 assistant,前插 synthetic user marker
    if flat and flat[0].type == "assistant":
        marker = make_user_message(PTL_RETRY_MARKER)
        marker.is_meta = True
        flat.insert(0, marker)
    return flat


def get_prompt_too_long_token_gap(summary_text: str) -> int | None:
    """从 PTL 错误文本解析 token gap。对应原版 getPromptTooLongTokenGap。"""
    import re
    m = re.search(r"(\d+)\s*tokens", summary_text)
    if m:
        return int(m.group(1))
    return None


async def compact_conversation(messages: list[Message], *,
                               client_config: Any, model: str,
                               suppress_follow_up: bool = False,
                               custom_instructions: str | None = None,
                               is_auto_compact: bool = False,
                               transcript_path: str | None = None,
                               attachments: list[Message] | None = None,
                               cwd: str | None = None) -> CompactionResult:
    """压缩对话。对应原版 compactConversation。"""
    # CMP-19:空消息列表直接报错(对应原版 messages.length === 0 -> throw)
    if not messages:
        raise ValueError("Not enough messages to compact: empty message list")

    pre_tokens = estimate_message_tokens(messages)
    # PreCompact hooks(注入 hook 指令 + 记录)
    hook_instructions = ""
    try:
        from ccp.services.hooks import execute_pre_compact_hooks
        from ccp.Tool import ToolUseContext
        ctx = ToolUseContext(cwd=cwd)
        pre_hook = await execute_pre_compact_hooks(ctx, trigger="auto" if is_auto_compact else "manual",
                                                    custom_instructions=custom_instructions)
        if pre_hook.additional_contexts:
            hook_instructions = "\n".join(pre_hook.additional_contexts)
    except Exception:
        pass
    full_instructions = (custom_instructions or "") + (("\n" + hook_instructions) if hook_instructions else "")
    prompt = get_compact_prompt(full_instructions or None)
    # CMP-3:用 get_messages_after_compact_boundary(保留上一轮 summary+后续)而非全量。
    # 再剥 is_compact_summary 标记,避免 normalize 的 _after_compact_boundary 再次截断
    # 丢掉上一轮摘要(摘要器能看到上一轮摘要增量更新)。
    import copy
    to_summarize = get_messages_after_compact_boundary(messages)
    to_summarize = [copy.copy(m) for m in to_summarize]
    for m in to_summarize:
        if getattr(m, "is_compact_summary", False):
            m.is_compact_summary = False

    # PTL 重试循环
    summary = ""
    usage = Usage()
    for _ in range(MAX_PTL_RETRIES + 1):
        summary, usage = await stream_compact_summary(
            to_summarize, prompt, client_config=client_config, model=model,
        )
        if not summary.startswith(PROMPT_TOO_LONG_ERROR_MESSAGE):
            break
        # PTL:截断最旧分组重试
        gap = get_prompt_too_long_token_gap(summary)
        truncated = truncate_head_for_ptl_retry(to_summarize, gap)
        # CMP-5:不可截断时 raise,避免以 PTL 错误文本当摘要
        if truncated is None:
            raise RuntimeError(PROMPT_TOO_LONG_ERROR_MESSAGE)
        to_summarize = truncated

    # CMP-18:检查空摘要/API错误摘要(对应原版 if (!summary) throw / startsWithApiErrorPrefix)
    if not summary:
        raise RuntimeError("Failed to generate conversation summary - response did not contain valid text content")
    if _starts_with_api_error_prefix(summary):
        raise RuntimeError(summary)

    trigger = "auto" if is_auto_compact else "manual"
    boundary = create_compact_boundary_message(trigger, pre_tokens)
    summary_msg = make_user_message(
        get_compact_user_summary_message(summary, suppress_follow_up, transcript_path),
    )
    summary_msg.is_meta = True
    summary_msg.is_compact_summary = True
    summary_msg.is_visible_in_transcript_only = True

    # 后压缩重新注入(文件/技能)
    reinjected = list(attachments or [])
    if cwd is not None:
        try:
            from ccp.services.compact.post_compact_reinject import (
                create_post_compact_file_attachments,
                create_skill_attachment,
            )
            reinjected = reinjected + create_post_compact_file_attachments(messages, cwd)
            # CMP-7:重新声明已调用技能(对应原版 createSkillAttachmentIfNeeded)
            skill_att = create_skill_attachment(messages)
            if skill_att is not None:
                reinjected.append(skill_att)
        except Exception:
            pass

    post_tokens = estimate_message_tokens([boundary, summary_msg] + reinjected)
    # PostCompact hooks
    try:
        from ccp.services.hooks import execute_post_compact_hooks
        from ccp.Tool import ToolUseContext
        ctx = ToolUseContext(cwd=cwd)
        await execute_post_compact_hooks(ctx, trigger="auto" if is_auto_compact else "manual")
    except Exception:
        pass
    return CompactionResult(
        boundary_marker=boundary,
        summary_messages=[summary_msg],
        attachments=reinjected,
        pre_compact_token_count=pre_tokens,
        post_compact_token_count=post_tokens,
        compaction_usage=usage,
    )


def _starts_with_api_error_prefix(summary: str) -> bool:
    """对应原版 startsWithApiErrorPrefix:检查摘要是否以 API 错误前缀开头。"""
    lower = summary.lower().strip()
    return any(lower.startswith(p) for p in _API_ERROR_PREFIXES)


def build_post_compact_messages(result: CompactionResult) -> list[Message]:
    """组装压缩后消息。对应原版 buildPostCompactMessages。

    顺序:[boundary_marker, *summary_messages, *strip_tool_use_results(messages_to_keep), *hook_results, *attachments]
    """
    msgs: list[Message] = [result.boundary_marker]
    msgs.extend(result.summary_messages)
    # messages_to_keep(部分压缩保留段):剥 toolUseResult(UI-only)
    for m in result.messages_to_keep:
        import copy
        nm = copy.copy(m)
        nm.tool_use_result = None
        msgs.append(nm)
    # CMP-21:hook_results(SessionStart hooks 重注入的 CLAUDE.md 等)
    msgs.extend(getattr(result, "hook_results", None) or [])
    msgs.extend(result.attachments)
    return msgs
