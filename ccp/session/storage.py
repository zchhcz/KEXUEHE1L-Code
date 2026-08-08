"""会话持久化。对应原版 src/utils/sessionStorage.js。

transcript 以 JSONL 存到 ~/.claude/projects/<encoded-cwd>/<session-id>.jsonl。
--resume/--continue 从磁盘加载。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ccp.session.messages import Message


def _claude_home() -> Path:
    return Path(os.path.expanduser("~/.claude"))


# 对齐原版 sessionStoragePortable.ts MAX_SANITIZED_LENGTH
_MAX_SANITIZED_LENGTH = 200


def _encode_cwd(cwd: str) -> str:
    """把 cwd 编码为目录名(对齐原版 sanitizePath)。

    L8 修复:原用 replace("\\","/").replace(":","").replace("/","-") 编码,
    C:\\dir\\foo -> C-dir-foo(删冒号 + 反斜杠转连字符 = 一个连字符);原版
    sanitizePath 把所有非字母数字字符替 '-',C:\\dir\\foo -> C--dir-foo(冒号
    和反斜杠各变 '-',= 两个连字符)。二者不同致跨工具 --resume 找不到对方创建
    的会话。原版 scheme 现已确认(sessionStoragePortable.ts:309 sanitizePath),
    DEFERRED"原版 scheme 未知"理由不成立。现对齐:re.sub 非字母数字->'-',
    超过 200 字符加 djb2 hash 后缀(对应原版 simpleHash = abs(djb2Hash).toString(36))。
    """
    sanitized = re.sub(r"[^a-zA-Z0-9]", "-", cwd)
    if len(sanitized) <= _MAX_SANITIZED_LENGTH:
        return sanitized or "default"
    return f"{sanitized[:_MAX_SANITIZED_LENGTH]}-{_simple_hash(cwd)}"


def _simple_hash(s: str) -> str:
    """对应原版 simpleHash = Math.abs(djb2Hash(str)).toString(36)。"""
    return _to_base36(abs(_djb2_hash(s)))


def _djb2_hash(s: str) -> int:
    """对应原版 djb2Hash(hash.ts):起始 0,((h<<5)-h+charCode)|0 32 位有符号。"""
    h = 0
    for ch in s:
        h = ((h << 5) - h + ord(ch)) & 0xFFFFFFFF
        if h >= 0x80000000:  # 转回 32 位有符号(对齐 JS | 0)
            h -= 0x100000000
    return h


def _to_base36(n: int) -> str:
    """对应 JS Number.prototype.toString(36)。"""
    if n == 0:
        return "0"
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out: list[str] = []
    while n:
        n, r = divmod(n, 36)
        out.append(digits[r])
    return "".join(reversed(out))


class SessionStorage:
    """对应原版 sessionStorage。"""

    def __init__(self, cwd: str, session_id: str):
        self.cwd = cwd
        self.session_id = session_id
        self.dir = _claude_home() / "projects" / _encode_cwd(cwd)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{session_id}.jsonl"

    def save(self, messages: list[Message]) -> None:
        """持久化整个 transcript(全量覆盖写 + 原子 rename)。

        对应原版 recordTranscript(增量追加新消息)。Python 复刻的 microcompact/
        compact 会**原地修改**已持久化消息(清空 tool_result / 替换历史),若用增量
        追加会保留陈旧内容、与内存不一致;且原实现 `open("a")` + 每轮遍历**整个**
        messages 列表,导致第 n 轮写入 1+2+...+n 条,O(n²) 重复(--resume 时上下文
        爆炸)。故改全量覆盖写:每轮把当前内存中的 messages 整块重写,经临时文件 +
        os.replace 原子替换,既消除重复又保证崩溃安全(写中途崩溃只会留下完整旧文件
        或完整新文件,不会半写)。

        CMP-22-b:save 时推导 parent_uuid(对应原版 recordTranscript 写入路径
        parentUuid = 上一条链参与消息的 uuid;compact_boundary 消息 parentUuid=null)。
        parent_uuid 不存于运行时 Message(运行时 messages 是顺序列表,链关系隐含),
        仅持久化到 JSONL 供 load 时按 UUID 链 relink preservedSegment。
        """
        try:
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                parent_uuid: str | None = None
                for msg in messages:
                    is_boundary = getattr(msg, "subtype", None) == "compact_boundary"
                    # boundary 自身 parent=null(对应原版 recordTranscript:
                    # parentUuid = isCompactBoundary ? null : effectiveParentUuid);
                    # 其余消息 parent = 运行中链上一条。
                    p_uuid = None if is_boundary else parent_uuid
                    f.write(json.dumps(_message_to_dict(msg, parent_uuid=p_uuid),
                                       ensure_ascii=False) + "\n")
                    # 链参与:boundary 也是 chain participant(原版 isChainParticipant =
                    # type !== 'progress';端口无 progress 类型 -> 全部参与,含 boundary),
                    # 故 boundary 推进运行 parent,使下一条消息 parent=boundary(而非跨
                    # boundary 指向压缩前消息)。
                    parent_uuid = msg.uuid
            os.replace(tmp, self.path)
        except Exception:
            pass

    def load(self) -> list[Message] | None:
        """加载整个 transcript。对应原版 resume。

        CMP-22-b:load 后调 applyPreservedSegmentRelinks -- 按最后一条 compact_boundary
        的 preservedSegment {headUuid, anchorUuid, tailUuid} 在 uuid->dict Map 上 walk
        tail->head 验证可达(segIsLive),然后 relink(head.parent=anchor;anchor 其它子->tail)
        + 清零保留段 stale usage + 物理删除 boundary 之前的非保留消息。对应原版
        sessionStorage.ts applyPreservedSegmentRelinks。无 preservedSegment(旧 transcript /
        未压缩)为 no-op。relink 在原始 dict 层进行(parentUuid 字段仅持久化用,运行时
        Message 无此字段),完成后再 _dict_to_message。
        """
        if not self.path.exists():
            return None
        dicts: list[dict] = []
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        dicts.append(json.loads(line))
                    except Exception:
                        continue
        except Exception:
            return None
        if not dicts:
            return None
        apply_preserved_segment_relinks(dicts)
        messages = [_dict_to_message(d) for d in dicts]
        return messages or None

    def reset(self) -> None:
        """清空当前 transcript(/clear)。"""
        try:
            if self.path.exists():
                self.path.unlink()
        except Exception:
            pass

    @staticmethod
    def list_sessions(cwd: str) -> list[dict]:
        """列出某 cwd 下的所有会话(供 --resume 选择)。"""
        d = _claude_home() / "projects" / _encode_cwd(cwd)
        if not d.exists():
            return []
        sessions = []
        for p in sorted(d.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
            sessions.append({
                "session_id": p.stem,
                "path": str(p),
                "mtime": p.stat().st_mtime,
                "size": p.stat().st_size,
            })
        return sessions


def _message_to_dict(msg: Message, *, parent_uuid: str | None = None) -> dict:
    return {
        "type": msg.type,
        "uuid": msg.uuid,
        # CMP-22-b:写时推导 parent_uuid(对应原版 recordTranscript parentUuid 字段)
        "parent_uuid": parent_uuid,
        "message": msg.message,
        "is_meta": msg.is_meta,
        "is_compact_summary": msg.is_compact_summary,
        "subtype": msg.subtype,
        "content": msg.content,
        "timestamp": msg.timestamp,
        "tool_use_result": msg.tool_use_result,
        # N5 修复:补全序列化字段(原仅 9 字段,丢 is_visible_in_transcript_only/
        # is_api_error_message/compact_metadata/extra)。--resume 后这些字段重置默认,
        # 致压缩摘要(is_visible_in_transcript_only=True)被错误发给 API 等。
        "is_visible_in_transcript_only": msg.is_visible_in_transcript_only,
        "is_api_error_message": msg.is_api_error_message,
        "compact_metadata": msg.compact_metadata,
        "extra": msg.extra,
    }


def _dict_to_message(d: dict) -> Message:
    return Message(
        type=d.get("type", "user"),
        uuid=d.get("uuid", ""),
        message=d.get("message", {}),
        is_meta=d.get("is_meta", False),
        is_compact_summary=d.get("is_compact_summary", False),
        subtype=d.get("subtype"),
        content=d.get("content"),
        timestamp=d.get("timestamp", 0),
        tool_use_result=d.get("tool_use_result"),
        # N5:对应回填(旧 transcript 缺字段时取默认值,向后兼容)
        is_visible_in_transcript_only=d.get("is_visible_in_transcript_only", False),
        is_api_error_message=d.get("is_api_error_message", False),
        compact_metadata=d.get("compact_metadata"),
        extra=d.get("extra") or {},
    )


def apply_preserved_segment_relinks(dicts: list[dict]) -> None:
    """CMP-22-b:对应原版 sessionStorage.ts applyPreservedSegmentRelinks(1876-1993)。

    preservedSegment 链路修复:压缩时被保留的旧消息段(head..tail)在物理上排在
    新摘要(anchor)之后,但语义上 anchor 应"指向"该段(继续该段对话)。load 时:

    1. 扫描找 absolute-last boundary(最后一条 compact_boundary)与 last-seg-boundary
       (最后一条带 preservedSegment 的 boundary)。二者可能不同:手动 /compact 在反应式
       compact 之后 -> seg 已 stale。
    2. 无 seg -> no-op(findUnresolvedToolUse 等读全量)。
    3. segIsLive = lastSegBoundaryIdx == absoluteLastBoundaryIdx。
    4. segIsLive 时:walk tail->head 经 parent_uuid 链收集 preservedUuids,验证可达。
       不可达 -> return(连同 prune 也跳过,resume 加载完整压缩前历史;原版注释:
       SDK 子进程在下一轮 qe:420 flush 前重启致 attachment 未 recordTranscript)。
    5. segIsLive 时:relink head.parent_uuid=anchorUuid;tail-splice(anchor 其它子
       parent 改指 tail);保留段 assistant 消息 usage 四 token 字段清零(磁盘上的
       input_tokens 反映压缩前 ~190K 上下文,不清零则 resume->瞬时 autocompact 螺旋)。
    6. prune:删除 absolute-last boundary 之前且不在 preservedUuids 的所有消息。
       segIsLive=false 时 preservedUuids 空 -> boundary 前全删(stale seg 作幻叶)。

    原地修改 dicts 列表(prune 用切片重建)。parent_uuid 仅持久化用,运行时 Message 无。
    """
    if not dicts:
        return

    last_seg: dict | None = None
    last_seg_boundary_idx = -1
    absolute_last_boundary_idx = -1
    # uuid -> idx Map(对齐原版 entryIndex)
    entry_index: dict[str, int] = {}
    for i, d in enumerate(dicts):
        uuid = d.get("uuid")
        if uuid:
            entry_index[uuid] = i
        if d.get("subtype") == "compact_boundary":
            absolute_last_boundary_idx = i
            seg = (d.get("compact_metadata") or {}).get("preservedSegment")
            if seg:
                last_seg = seg
                last_seg_boundary_idx = i

    # 无 seg -> no-op
    if last_seg is None:
        return

    seg_is_live = last_seg_boundary_idx == absolute_last_boundary_idx

    # uuid -> dict Map(对齐原版 messages Map)
    by_uuid: dict[str, dict] = {}
    for d in dicts:
        uuid = d.get("uuid")
        if uuid:
            by_uuid[uuid] = d

    preserved_uuids: set[str] = set()

    if seg_is_live:
        # walk tail->head 经 parent_uuid 链
        walk_seen: set[str] = set()
        cur = by_uuid.get(last_seg.get("tailUuid"))
        reached_head = False
        while cur is not None and cur.get("uuid") not in walk_seen:
            cur_uuid = cur.get("uuid")
            walk_seen.add(cur_uuid)
            preserved_uuids.add(cur_uuid)
            if cur_uuid == last_seg.get("headUuid"):
                reached_head = True
                break
            parent = cur.get("parent_uuid")
            cur = by_uuid.get(parent) if parent else None
        if not reached_head:
            # tail->head walk 断 -> no-op(连 prune 也跳过)
            return

        # relink head.parent_uuid = anchorUuid
        head_uuid = last_seg.get("headUuid")
        anchor_uuid = last_seg.get("anchorUuid")
        tail_uuid = last_seg.get("tailUuid")
        head = by_uuid.get(head_uuid)
        if head is not None:
            head["parent_uuid"] = anchor_uuid

        # tail-splice:anchor 其它子(parent==anchor 且 != head)parent 改指 tail
        for d in dicts:
            if d.get("parent_uuid") == anchor_uuid and d.get("uuid") != head_uuid:
                d["parent_uuid"] = tail_uuid

        # zero stale usage:保留段 assistant 消息四 token 字段清零
        for uuid in preserved_uuids:
            m = by_uuid.get(uuid)
            if m is None or m.get("type") != "assistant":
                continue
            msg_field = m.get("message")
            if not isinstance(msg_field, dict):
                continue
            usage = msg_field.get("usage")
            if not isinstance(usage, dict):
                usage = {}
            msg_field["usage"] = {
                **usage,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            }

    # prune:absolute-last boundary 之前且不在 preservedUuids 的全删
    # segIsLive=false 时 preservedUuids 空 -> boundary 前全删
    new_dicts = []
    for i, d in enumerate(dicts):
        if i < absolute_last_boundary_idx:
            if d.get("uuid") in preserved_uuids:
                new_dicts.append(d)
            # else prune
        else:
            new_dicts.append(d)
    dicts[:] = new_dicts
