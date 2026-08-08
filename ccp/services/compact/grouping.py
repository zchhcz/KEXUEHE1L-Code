"""消息按 API 轮分组。对应原版 src/services/compact/grouping.ts::groupMessagesByApiRound。

在 API 轮边界切分:新 assistant 响应(message.id 与前一个 assistant 不同)开新组。
同一 API 响应的流式块共享 id,留在一组。
"""

from __future__ import annotations

from ccp.session.messages import Message


def group_messages_by_api_round(messages: list[Message]) -> list[list[Message]]:
    """把消息按 API 轮分组。对应原版 groupMessagesByApiRound。"""
    groups: list[list[Message]] = []
    current: list[Message] = []
    last_assistant_id: str | None = None
    for msg in messages:
        if msg.type == "assistant":
            mid = msg.message.get("id")
            if mid != last_assistant_id and current:
                groups.append(current)
                current = []
            last_assistant_id = mid
        current.append(msg)
    if current:
        groups.append(current)
    return groups
