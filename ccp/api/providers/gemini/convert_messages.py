"""Anthropic 消息 -> Gemini contents。对应 @ant/model-provider/providers/gemini/convertMessages.ts。

- system prompt -> systemInstruction.parts[{text}]
- role:user/assistant -> contents[{role:user|model, parts[]}]
- text -> {text}(带 thoughtSignature)
- thinking -> {text, thought:true, thoughtSignature}
- tool_use -> {functionCall:{name, args}}(+thoughtSignature)
- tool_result -> {functionResponse:{name, response}}(name 由 tool_use id 反查)
- image -> {inlineData:{mimeType,data}};url 图像转文本描述(Gemini 不支持 url)
"""

from __future__ import annotations

import json
from typing import Any

from ccp.api.providers.gemini.types import GEMINI_THOUGHT_SIGNATURE_FIELD


def anthropic_messages_to_gemini(
    api_messages: list[dict], system_prompt: list[str]
) -> dict:
    """内部归一化消息 -> Gemini contents + systemInstruction。"""
    contents: list[dict] = []
    tool_names_by_id: dict[str, str] = {}

    for msg in api_messages:
        role = msg.get("role")
        content = msg.get("content")
        if role == "assistant":
            parts = _convert_assistant(content)
            if parts:
                contents.append({"role": "model", "parts": parts})
            # 收集 tool_use id->name 供后续 tool_result 反查
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_names_by_id[block.get("id")] = block.get("name")
        elif role == "user":
            parts = _convert_user(content, tool_names_by_id)
            if parts:
                contents.append({"role": "user", "parts": parts})

    out: dict[str, Any] = {"contents": contents}
    system_text = _system_prompt_to_text(system_prompt)
    if system_text:
        out["systemInstruction"] = {"parts": [{"text": system_text}]}
    return out


def _system_prompt_to_text(system_prompt: list[str]) -> str:
    if not system_prompt:
        return ""
    return "\n\n".join(s for s in system_prompt if s)


def _convert_user(content: Any, tool_names_by_id: dict[str, str]) -> list[dict]:
    if isinstance(content, str):
        return _text_parts(content)
    if not isinstance(content, list):
        return []
    parts: list[dict] = []
    for block in content:
        if isinstance(block, str):
            parts.extend(_text_parts(block))
            continue
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            parts.extend(_text_parts(block.get("text"), _thought_sig(block)))
        elif btype == "tool_result":
            parts.append(_convert_tool_result(block, tool_names_by_id))
        elif btype == "image":
            parts.extend(_convert_image(block))
    return parts


def _convert_assistant(content: Any) -> list[dict]:
    if isinstance(content, str):
        return _text_parts(content)
    if not isinstance(content, list):
        return []
    parts: list[dict] = []
    for block in content:
        if isinstance(block, str):
            parts.extend(_text_parts(block))
            continue
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            parts.extend(_text_parts(block.get("text"), _thought_sig(block)))
        elif btype == "thinking":
            tp = _thinking_part(block.get("thinking"), _thought_sig(block) or block.get("signature"))
            if tp:
                parts.append(tp)
        elif btype == "tool_use":
            part: dict = {
                "functionCall": {
                    "name": block.get("name"),
                    "args": _normalize_tool_use_input(block.get("input")),
                }
            }
            # P1 修复:query.py signature_delta 统一存入 signature 字段(不区分块类型),
            # tool_use 的 thoughtSignature 也落在 signature 上,此处 fallback 取回
            # (同 thinking 分支 _thought_sig(block) or block.get("signature") 模式)。
            sig = _thought_sig(block) or block.get("signature")
            if sig:
                part["thoughtSignature"] = sig
            parts.append(part)
    return parts


def _text_parts(value: Any, thought_signature: str | None = None) -> list[dict]:
    if not isinstance(value, str) or not value:
        return []
    part: dict = {"text": value}
    if thought_signature:
        part["thoughtSignature"] = thought_signature
    return [part]


def _thinking_part(value: Any, thought_signature: str | None = None) -> dict | None:
    if not isinstance(value, str) or not value:
        return None
    part: dict = {"text": value, "thought": True}
    if thought_signature:
        part["thoughtSignature"] = thought_signature
    return part


def _convert_tool_result(block: dict, tool_names_by_id: dict[str, str]) -> dict:
    name = tool_names_by_id.get(block.get("tool_use_id")) or block.get("tool_use_id")
    return {
        "functionResponse": {
            "name": name,
            "response": _tool_result_to_response(block),
        }
    }


def _convert_image(block: dict) -> list[dict]:
    source = block.get("source")
    if not isinstance(source, dict):
        return []
    if source.get("type") == "base64" and isinstance(source.get("data"), str):
        media_type = source.get("media_type") or "image/png"
        return [{"inlineData": {"mimeType": media_type, "data": source["data"]}}]
    if source.get("type") == "url" and isinstance(source.get("url"), str):
        # Gemini 不支持 url 图像 -> 转文本描述
        return _text_parts(f"[image: {source['url']}]")
    return []


def _normalize_tool_use_input(inp: Any) -> dict:
    if isinstance(inp, str):
        parsed = _safe_json(inp)
        if isinstance(parsed, dict):
            return parsed
        return {} if parsed is None else {"value": parsed}
    if isinstance(inp, dict):
        return inp
    # P11 修复:None 输入原返回 {},原版返回 {"value": null}
    return {"value": None} if inp is None else {"value": inp}


def _tool_result_to_response(block: dict) -> dict:
    result = _normalize_tool_result_content(block.get("content"))
    if isinstance(result, dict):
        if block.get("is_error"):
            return {**result, "is_error": True}
        return result
    out: dict = {"result": result}
    if block.get("is_error"):
        out["is_error"] = True
    return out


def _normalize_tool_result_content(content: Any) -> Any:
    if isinstance(content, str):
        parsed = _safe_json(content)
        return parsed if parsed is not None else content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict) and isinstance(p.get("text"), str):
                parts.append(p["text"])
        text = "\n".join(p for p in parts if p)  # filter Boolean 后 join
        parsed = _safe_json(text)
        return parsed if parsed is not None else text
    return content if content is not None else ""


def _safe_json(s: str | None):
    if not s:
        return None
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return None


def _thought_sig(block: dict) -> str | None:
    sig = block.get(GEMINI_THOUGHT_SIGNATURE_FIELD)
    return sig if isinstance(sig, str) and sig else None
