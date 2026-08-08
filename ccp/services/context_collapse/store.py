"""Context Collapse 存储:commit-log 投影模型。对应原版 src/services/contextCollapse/

原版 contextCollapse/ 在本逆向版是 stub(逻辑被剥离),按其接口 + query.ts 集成点实现真实版:
- Collapse = {span_uuids, summary, created_at}
- staged + committed 两队列
- project_view(messages):把 committed collapses 的 span 段替换为 summary user 消息
  (读时投影,REPL 保留全量;对应原版 projectView)
- recover_from_overflow(messages):commit 所有 staged collapses -> 返回 project_view(drain)
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ccp.session.messages import Message, make_user_message


@dataclass
class Collapse:
    """一个 context collapse:消息段已被颗粒化摘要替换。"""
    span_uuids: list[str]
    summary: str
    created_at: float = field(default_factory=time.time)


@dataclass
class CollapseStats:
    collapsed_spans: int = 0
    collapsed_messages: int = 0
    staged_spans: int = 0
    health: dict = field(default_factory=lambda: {
        "totalSpawns": 0, "totalErrors": 0, "lastError": None, "emptySpawnWarningEmitted": False, "totalEmptySpawns": 0,
    })


class CollapseStore:
    """commit-log 存储。对应原版 contextCollapse store。

    staged:待提交的 collapses(生成后未 commit)
    committed:已提交的 collapses(投影时替换消息段)
    """

    def __init__(self) -> None:
        self.staged: list[Collapse] = []
        self.committed: list[Collapse] = []
        self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    def enable(self) -> None:
        self._enabled = True

    def disable(self) -> None:
        self._enabled = False

    def reset(self) -> None:
        """重置(对应原版 resetContextCollapse)。"""
        self.staged.clear()
        self.committed.clear()
        self._enabled = False

    def stage_collapse(self, span_uuids: list[str], summary: str) -> Collapse:
        """生成并暂存一个 collapse。对应原版 stage。"""
        c = Collapse(span_uuids=span_uuids, summary=summary)
        self.staged.append(c)
        return c

    def commit_staged(self) -> int:
        """提交所有暂存 collapse -> committed。返回提交数。对应原版 drain。"""
        n = len(self.staged)
        self.committed.extend(self.staged)
        self.staged.clear()
        return n

    def project_view(self, messages: list[Message]) -> list[Message]:
        """读时投影:把 committed collapses 的 span 段替换为 summary 消息。对应原版 projectView。

        对每个 committed collapse,找到 span_uuids 在消息中的连续段(按 uuid),
        替换为一条 summary user 消息(保留在边界标记之后)。

        CMP-12 修复:span 不完整(只含 tool_use 不含 tool_result,如 streaming 中途)时,
        projected 含孤立 tool_result(其 tool_use 已被 collapse 删除)-> API 422。
        投影后扫描孤立 tool_result 并删除其块(仅删孤立块,不删整条消息)。
        """
        if not self.committed:
            return list(messages)
        # 构建 uuid -> index 映射
        uuid_to_idx: dict[str, int] = {}
        for i, m in enumerate(messages):
            uuid_to_idx[m.uuid] = i
        # 收集所有已 collapse 的 uuid 集合(连续段)
        collapsed_uuids: set[str] = set()
        collapse_summaries: list[tuple[set[str], str]] = []
        for c in self.committed:
            s = set(c.span_uuids)
            collapse_summaries.append((s, c.summary))
            collapsed_uuids.update(s)

        if not collapsed_uuids:
            return list(messages)

        out: list[Message] = []
        i = 0
        while i < len(messages):
            m = messages[i]
            if m.uuid in collapsed_uuids:
                # 找到这是哪个 collapse(以及其完整 span 范围)
                matched_summary = None
                matched_span: set[str] = set()
                for span, summary in collapse_summaries:
                    if m.uuid in span:
                        matched_summary = summary
                        matched_span = span
                        break
                if matched_summary is not None:
                    # 跳过整个 span(连续段)
                    j = i
                    while j < len(messages) and messages[j].uuid in matched_span:
                        j += 1
                    out.append(make_user_message(matched_summary))
                    i = j
                    continue
            out.append(m)
            i += 1

        # CMP-12:清理孤立 tool_result(其 tool_use_id 不在 projected 任何 assistant 中)
        out = _remove_orphan_tool_results(out)
        return out

    def get_stats(self) -> CollapseStats:
        collapsed_msgs = sum(len(c.span_uuids) for c in self.committed)
        return CollapseStats(
            collapsed_spans=len(self.committed),
            collapsed_messages=collapsed_msgs,
            staged_spans=len(self.staged),
        )


def _remove_orphan_tool_results(messages: list[Message]) -> list[Message]:
    """删除孤立 tool_result(其 tool_use_id 不在消息列表的任何 assistant tool_use 中)。

    CMP-12 修复:context_collapse project_view 把含 tool_use 的 assistant 段替换为
    summary 后,段外匹配的 tool_result 变孤立 -> API 422。仅删孤立 tool_result 块,
    不删整条消息(消息中可能还有其他非 tool_result 块)。

    block 可能是 dict 或 ToolUseBlock/ToolResultBlock dataclass(与 micro_compact 的
    _block_type/_block_get 双模式约定一致),两者都要支持。
    """
    def _btype(b) -> str | None:
        if isinstance(b, dict):
            return b.get("type")
        return getattr(b, "type", None)

    def _bget(b, key, default=None):
        if isinstance(b, dict):
            return b.get(key, default)
        return getattr(b, key, default)

    # 收集所有 tool_use id
    tool_use_ids: set[str] = set()
    for msg in messages:
        if msg.type != "assistant":
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            continue
        for b in content:
            if _btype(b) == "tool_use":
                tid = _bget(b, "id", "")
                if tid:
                    tool_use_ids.add(tid)
    # 删除孤立 tool_result 块
    import copy
    out: list[Message] = []
    for msg in messages:
        if msg.type != "user":
            out.append(msg)
            continue
        content = msg.api_content()
        if not isinstance(content, list):
            out.append(msg)
            continue
        new_content = []
        changed = False
        for b in content:
            if _btype(b) == "tool_result" and _bget(b, "tool_use_id", "") not in tool_use_ids:
                changed = True  # 跳过孤立 tool_result
            else:
                new_content.append(b)
        if not changed:
            out.append(msg)
            continue
        if not new_content:
            # 整条消息都是孤立 tool_result -> 跳过
            continue
        new_msg = copy.copy(msg)
        new_msg.message = dict(msg.message)
        new_msg.message["content"] = new_content
        out.append(new_msg)
    return out
