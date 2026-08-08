"""Anthropic 消息 -> OpenAI 消息。对应 @ant/model-provider/shared/openaiConvertMessages.ts。

入参 ``api_messages`` 是 ``normalize_messages_for_api`` 产出的 ``[{role, content:[blocks]}]``,
``system_prompt`` 是字符串数组。产出 OpenAI chat completions messages:
- system prompt -> role:system(前置)
- tool_use -> assistant.tool_calls[]
- tool_result -> role:tool(tool_call_id)消息,**必须在 user 文本之前**(OpenAI 要求紧跟 tool_calls)
- thinking -> reasoning_content(DeepSeek thinking 回传必需)
- image -> image_url(data: 或 url)
- cache_control -> 剥离
"""

from __future__ import annotations

import json
from typing import Any


def anthropic_messages_to_openai(
    api_messages: list[dict], system_prompt: list[str]
) -> list[dict]:
    """内部归一化消息 -> OpenAI messages 数组。"""
    result: list[dict] = []

    system_text = system_prompt_to_text(system_prompt)
    if system_text:
        result.append({"role": "system", "content": system_text})

    for msg in api_messages:
        role = msg.get("role")
        content = msg.get("content")
        if role == "user":
            result.extend(_convert_user(content))
        elif role == "assistant":
            result.extend(_convert_assistant(content))
    return result


def system_prompt_to_text(system_prompt: list[str]) -> str:
    if not system_prompt:
        return ""
    return "\n\n".join(s for s in system_prompt if s)


def _convert_user(content: Any) -> list[dict]:
    result: list[dict] = []
    if isinstance(content, str):
        result.append({"role": "user", "content": content})
        return result
    if not isinstance(content, list):
        return result

    text_parts: list[str] = []
    tool_results: list[dict] = []
    image_parts: list[dict] = []

    for block in content:
        if isinstance(block, str):
            text_parts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text_parts.append(block.get("text", ""))
        elif btype == "tool_result":
            tool_results.append(block)
        elif btype == "image":
            img = _convert_image(block)
            if img:
                image_parts.append(img)
        # 其他块(attachment 等)跳过

    # 关键:tool 消息必须在 user 文本之前(OpenAI 要求 tool_call 后紧跟 tool 消息)
    for tr in tool_results:
        result.append(_convert_tool_result(tr))

    if image_parts:
        multi: list[dict] = []
        if text_parts:
            multi.append({"type": "text", "text": "\n".join(text_parts)})
        multi.extend(image_parts)
        result.append({"role": "user", "content": multi})
    elif text_parts:
        result.append({"role": "user", "content": "\n".join(text_parts)})
    return result


def _convert_tool_result(block: dict) -> dict:
    content = block.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, str):
                parts.append(c)
            elif isinstance(c, dict) and c.get("type") == "text":
                parts.append(c.get("text", ""))
            elif isinstance(c, dict) and "text" in c:
                parts.append(c["text"])
        text = "\n".join(p for p in parts if p)
    else:
        text = ""
    return {"role": "tool", "tool_call_id": block.get("tool_use_id"), "content": text}


def _convert_assistant(content: Any) -> list[dict]:
    if isinstance(content, str):
        return [{"role": "assistant", "content": content}]
    if not isinstance(content, list):
        return [{"role": "assistant", "content": ""}]

    text_parts: list[str] = []
    tool_calls: list[dict] = []
    reasoning_parts: list[str] = []

    for block in content:
        if isinstance(block, str):
            text_parts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text_parts.append(block.get("text", ""))
        elif btype == "tool_use":
            inp = block.get("input")
            arguments = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False)
            tool_calls.append(
                {
                    "id": block.get("id"),
                    "type": "function",
                    "function": {"name": block.get("name", ""), "arguments": arguments},
                }
            )
        elif btype == "thinking":
            thinking = block.get("thinking")
            if isinstance(thinking, str):
                # DeepSeek thinking 模式:空串也要回传(否则 400)
                reasoning_parts.append(thinking)
        # redacted_thinking / server_tool_use 跳过

    msg: dict = {"role": "assistant", "content": "\n".join(text_parts) if text_parts else None}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    if reasoning_parts:
        msg["reasoning_content"] = "\n".join(reasoning_parts)
    return [msg]


def _convert_image(block: dict) -> dict | None:
    source = block.get("source")
    if not isinstance(source, dict):
        return None
    if source.get("type") == "base64" and isinstance(source.get("data"), str):
        media_type = source.get("media_type") or "image/png"
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{media_type};base64,{source['data']}"},
        }
    if source.get("type") == "url" and isinstance(source.get("url"), str):
        return {"type": "image_url", "image_url": {"url": source["url"]}}
    return None
