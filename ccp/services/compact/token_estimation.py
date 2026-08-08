"""Token 估算。对应原版 src/services/tokenEstimation.ts + compact/tokenEstimation。

不依赖真实 tokenizer,用字符数近似(保守 ×4/3 padding)。
图 = 2000 token/张。
"""

from __future__ import annotations

from typing import Any

from ccp.session.messages import Message

# 图像 token 估算(对应原版 images=2000 tokens each)
TOKENS_PER_IMAGE = 2000


def rough_token_count(text: str) -> int:
    """粗略 token 计数。对应原版 roughTokenCountEstimation。

    ≈ len / 4,再 ×4/3 padding 保守上取。
    """
    if not text:
        return 0
    return max(1, int(len(text) / 4 * 4 / 3))


def calculate_tool_result_tokens(content: Any) -> int:
    """估算 tool_result 内容的 token 数。对应原版 calculateToolResultTokens。

    图 = 2000/张;text 按 rough_token_count;list 递归累加。
    """
    if content is None:
        return 0
    if isinstance(content, str):
        return rough_token_count(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "image":
                    total += TOKENS_PER_IMAGE
                elif block.get("type") == "text":
                    total += rough_token_count(block.get("text", ""))
                else:
                    total += rough_token_count(str(block))
            else:
                total += rough_token_count(str(block))
        return total
    return rough_token_count(str(content))


def estimate_message_tokens(messages: list[Message]) -> int:
    """估算消息列表总 token 数。对应原版 estimateMessageTokens。

    遍历 user/assistant:text 块 / tool_result / thinking / tool_use(name+JSON input)。
    """
    total = 0
    for msg in messages:
        if msg.type not in ("user", "assistant"):
            continue
        content = msg.api_content()
        if isinstance(content, str):
            total += rough_token_count(content)
            continue
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                total += rough_token_count(str(block))
                continue
            btype = block.get("type")
            if btype == "text":
                total += rough_token_count(block.get("text", ""))
            elif btype == "tool_result":
                total += calculate_tool_result_tokens(block.get("content"))
            elif btype == "thinking":
                total += rough_token_count(block.get("thinking", ""))
            elif btype == "tool_use":
                import json
                inp = block.get("input", {})
                total += rough_token_count(block.get("name", ""))
                try:
                    total += rough_token_count(json.dumps(inp))
                except (TypeError, ValueError):
                    total += rough_token_count(str(inp))
    return total
