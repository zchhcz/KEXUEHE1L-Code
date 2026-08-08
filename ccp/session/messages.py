"""消息与内容块类型。严格对应原版 @ant/model-provider/src/types/message.ts。

消息分两类:
- 内部 Message(带 uuid/type/message{role,id,content,usage}):用于会话状态、transcript 持久化。
- API 消息(normalized):归一化后发给 Anthropic Messages API 的 {role, content}。

content 是 string 或 ContentBlock 列表。ContentBlock 类型对应 Anthropic 规范:
  text / tool_use / tool_result / thinking / image / redacted_thinking
"""

from __future__ import annotations

import time
import uuid as _uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Union

# ============================================================================
# 内容块  (对应 Anthropic ContentBlock 规范)
# ============================================================================

TextBlock = dict  # {"type": "text", "text": str, "cache_control"?: {...}}


@dataclass
class ToolUseBlock:
    """模型发出的工具调用块。"""

    type: Literal["tool_use"] = "tool_use"
    id: str = ""
    name: str = ""
    input: dict = field(default_factory=dict)


@dataclass
class ToolResultBlock:
    """工具执行结果块(发给 API)。"""

    type: Literal["tool_result"] = "tool_result"
    tool_use_id: str = ""
    content: Any = None  # str | list[text/image block]
    is_error: bool = False
    cache_control: dict | None = None


@dataclass
class ThinkingBlock:
    """模型思维块(extended thinking)。"""

    type: Literal["thinking"] = "thinking"
    thinking: str = ""
    signature: str = ""


@dataclass
class ImageBlock:
    """图片块。"""

    type: Literal["image"] = "image"
    source: dict = field(default_factory=dict)  # {"type":"base64","media_type":...,"data":...}


@dataclass
class RedactedThinkingBlock:
    type: Literal["redacted_thinking"] = "redacted_thinking"
    data: str = ""


ContentBlock = Union[ToolUseBlock, ToolResultBlock, ThinkingBlock, ImageBlock, RedactedThinkingBlock, dict]
ContentItem = ContentBlock
MessageContent = Union[str, list[ContentBlock]]


def text_block(text: str, cache_control: dict | None = None) -> dict:
    b: dict = {"type": "text", "text": text}
    if cache_control:
        b["cache_control"] = cache_control
    return b


def tool_use_block(id_: str, name: str, input_: dict) -> ToolUseBlock:
    return ToolUseBlock(id=id_, name=name, input=input_)


def tool_result_block(tool_use_id: str, content: Any, is_error: bool = False) -> ToolResultBlock:
    return ToolResultBlock(tool_use_id=tool_use_id, content=content, is_error=is_error)


# ============================================================================
# Usage  (对应原版 BetaUsage)
# ============================================================================
@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    server_tool_use: dict | None = None
    service_tier: str | None = None

    def add(self, other: "Usage") -> "Usage":
        """累加 usage(对应原版 accumulateUsage)。"""
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_creation_input_tokens=self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
        )


EMPTY_USAGE = Usage()


# ============================================================================
# 消息类型  (对应原版 Message / UserMessage / AssistantMessage / SystemMessage)
# ============================================================================
MessageType = Literal[
    "user",
    "assistant",
    "system",
    "attachment",
    "progress",
    "grouped_tool_use",
    "collapsed_read_search",
]


@dataclass
class Message:
    """内部消息。对应原版 Message。

    message.content 是 string | ContentBlock[]。
    message.usage 仅 assistant 消息有(BetaUsage)。
    """

    type: MessageType
    uuid: str = field(default_factory=lambda: _uuid.uuid4().hex)
    # message 子对象: {"role": ..., "id": ..., "content": ..., "usage": ...}
    message: dict = field(default_factory=dict)
    is_meta: bool = False
    is_compact_summary: bool = False
    tool_use_result: Any = None
    is_visible_in_transcript_only: bool = False
    # API 错误消息标记(对应原版 isApiErrorMessage;用于 prompt-too-long 截留判定)
    is_api_error_message: bool = False
    # system 消息附带的可选字段
    subtype: str | None = None
    content: str | None = None  # system 消息可直接放文本
    timestamp: float = field(default_factory=time.time)
    # 压缩元数据(对应原版 compactMetadata:trigger/pre_tokens/messages_summarized/preserved_segment)
    compact_metadata: dict | None = None
    # 额外字段兜底(对应原版 [key: string]: unknown)
    extra: dict = field(default_factory=dict)

    def role(self) -> str:
        return self.message.get("role", self.type)

    def api_content(self) -> Any:
        """取发给 API 的 content。"""
        return self.message.get("content")


def make_user_message(content: Any, *, uuid: str | None = None) -> Message:
    """构造 UserMessage。对应原版 createUserMessage。"""
    return Message(
        type="user",
        uuid=uuid or _uuid.uuid4().hex,
        message={"role": "user", "content": content},
    )


def make_assistant_message(content: Any, *, uuid: str | None = None, message_id: str | None = None,
                            usage: Usage | None = None, model: str | None = None) -> Message:
    """构造 AssistantMessage。对应原版 assistantMessageToMessageParam。"""
    msg: dict = {"role": "assistant", "content": content}
    if message_id:
        msg["id"] = message_id
    if model:
        msg["model"] = model
    if usage is not None:
        msg["usage"] = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_creation_input_tokens": usage.cache_creation_input_tokens,
            "cache_read_input_tokens": usage.cache_read_input_tokens,
        }
    return Message(type="assistant", uuid=uuid or _uuid.uuid4().hex, message=msg)


def make_system_message(text: str, *, subtype: str | None = None, uuid: str | None = None) -> Message:
    """构造 SystemMessage。"""
    return Message(
        type="system",
        uuid=uuid or _uuid.uuid4().hex,
        subtype=subtype,
        content=text,
        message={"role": "system", "content": text},
    )


def make_tool_result_message(tool_use_id: str, content: Any, is_error: bool = False) -> Message:
    """构造承载工具结果的 user 消息(Anthropic 协议:tool_result 放在 user 消息的 content 里)。"""
    return make_user_message([tool_result_block(tool_use_id, content, is_error)])


# ============================================================================
# 流式事件  (对应原版 StreamEvent)
# ============================================================================
StreamEvent = dict  # {"type": "message_start" | "content_block_start" | ... , ...}


# ============================================================================
# 会话状态快照/边界  (对应原版 SystemCompactBoundaryMessage 等,此处简化)
# ============================================================================
@dataclass
class CompactBoundary:
    """压缩边界标记:边界之前的历史已被摘要,不再发给 API。"""

    uuid: str = field(default_factory=lambda: _uuid.uuid4().hex)


def get_messages_after_compact_boundary(messages: list[Message]) -> list[Message]:
    """取最近一次压缩边界之后的消息(对应原版 getMessagesAfterCompactBoundary)。"""
    idx = -1
    for i, m in enumerate(messages):
        if getattr(m, "is_compact_summary", False):
            idx = i
    if idx == -1:
        return list(messages)
    return messages[idx:]
