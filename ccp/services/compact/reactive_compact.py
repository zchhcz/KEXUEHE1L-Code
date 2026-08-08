"""Reactive Compact:prompt-too-long 时单次压缩重试。对应原版 src/services/compact/reactiveCompact.ts。

try_reactive_compact:has_attempted/aborted 守卫,单次 compact_conversation(is_auto_compact=True)。
is_withheld_prompt_too_long:判定是否截留 PTL 错误待恢复。
"""

from __future__ import annotations

import os
from typing import Any

from ccp.session.messages import Message
from ccp.services.compact.compact import CompactionResult, compact_conversation


def is_reactive_compact_enabled() -> bool:
    """对应原版 isReactiveCompactEnabled(env KEXUEHE1L_DISABLE_COMPACT 关)。"""
    return not os.environ.get("KEXUEHE1L_DISABLE_COMPACT")


def is_withheld_prompt_too_long(message: Message | None) -> bool:
    """判定是否为截留的 prompt-too-long 错误消息。对应原版 isWithheldPromptTooLong。"""
    if message is None:
        return False
    return bool(getattr(message, "is_api_error_message", False)) and _is_ptl_message(message)


def _is_ptl_message(message: Message) -> bool:
    content = message.api_content()
    text = content if isinstance(content, str) else str(content)
    return "prompt is too long" in text.lower()


async def try_reactive_compact(*, has_attempted: bool, aborted: bool,
                               messages: list[Message], client_config: Any, model: str,
                               transcript_path: str | None = None,
                               cwd: str | None = None) -> CompactionResult | None:
    """单次 reactive compact。对应原版 tryReactiveCompact。

    has_attempted/aborted -> None;否则 compact_conversation(is_auto_compact=True, suppress=True)。
    出错 -> None。
    """
    if has_attempted or aborted:
        return None
    try:
        result = await compact_conversation(
            messages,
            client_config=client_config, model=model,
            suppress_follow_up=True, is_auto_compact=True,
            transcript_path=transcript_path, cwd=cwd,
        )
        return result
    except Exception:
        return None
