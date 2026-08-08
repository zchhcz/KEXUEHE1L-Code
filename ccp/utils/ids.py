"""ID 生成。对应原版 src/types/ids.ts 的 SessionId / AgentId。

SessionId 唯一标识一个会话;AgentId 唯一标识一个子 agent。
原版用 branded type 防止混用,Python 端用 NewType + 生成函数表达同样的意图。
"""

from __future__ import annotations

import re
import uuid as _uuid
from typing import NewType

SessionId = NewType("SessionId", str)
AgentId = NewType("AgentId", str)

# 原版正则: ^a(?:.+-)?[0-9a-f]{16}$ -- 'a' + 可选 '<label>-' + 16 hex
_AGENT_ID_PATTERN = re.compile(r"^a(?:.+-)?[0-9a-f]{16}$")


def as_session_id(id_: str) -> SessionId:
    """把原始字符串标记为 SessionId。"""
    return SessionId(id_)


def as_agent_id(id_: str) -> AgentId:
    """把原始字符串标记为 AgentId。"""
    return AgentId(id_)


def create_session_id() -> SessionId:
    """生成新会话 ID(uuid4 hex)。对应原版 getSessionId 的生成。"""
    return SessionId(_uuid.uuid4().hex)


def create_agent_id(label: str | None = None) -> AgentId:
    """生成新 agent ID:'a' + 可选 '<label>-' + 16 hex。对应原版 createAgentId()。"""
    hex_part = _uuid.uuid4().hex[:16]
    if label:
        return AgentId(f"a{label}-{hex_part}")
    return AgentId(f"a{hex_part}")


def is_agent_id(value: str) -> bool:
    """校验字符串是否符合 AgentId 格式。"""
    return bool(_AGENT_ID_PATTERN.match(value))
