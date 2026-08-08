"""压缩后清理:重置缓存/追踪结构。对应原版 src/services/compact/postCompactCleanup.ts。

run_post_compact_cleanup:在 auto-compact 与手动 /compact 后调用。
简化:重置微压缩状态、session messages 缓存等(本移植无大量缓存,以 no-op + 钩子为主)。
"""

from __future__ import annotations


def _is_main_thread_compact(query_source: str | None) -> bool:
    """对应原版 isMainThreadCompact。只主线程才重置 microcompact 状态。

    CMP-13 修复:原无条件调 reset_last_query_ts,子 agent(query_source='agent:*')
    压缩后清父线程 microcompact 时间戳。加守卫:仅 query_source 为 None /
    'repl_main_thread' / 'sdk' 时才重置。
    """
    if query_source is None:
        return True
    if query_source == "repl_main_thread" or query_source.startswith("repl_main_thread"):
        return True
    if query_source == "sdk":
        return True
    return False


def run_post_compact_cleanup(query_source: str | None = None) -> None:
    """对应原版 runPostCompactCleanup。

    重置:微压缩状态、CLAUDE.md 缓存、classifier approvals、system prompt sections。
    本移植多数缓存不存在,此处清微压缩时间戳 + 通用清理钩子。

    CMP-13 修复:仅主线程(query_source 为 None/repl_main_thread/sdk)才重置
    microcompact 状态,避免子 agent 压缩清父线程时间戳。
    """
    # 微压缩状态重置(仅主线程)
    if _is_main_thread_compact(query_source):
        try:
            from ccp.services.compact.micro_compact import reset_last_query_ts
            reset_last_query_ts()
        except Exception:
            pass
        # CMP-13:仅主线程才 reset context collapse(对应原版 isMainThreadCompact 守卫),
        # 避免子 agent 压缩清父线程 collapse store
        try:
            from ccp.services.context_collapse.collapse import reset_context_collapse
            reset_context_collapse()
        except Exception:
            pass
    # 子模块可注册清理回调
    for cb in list(_CLEANUP_CALLBACKS):
        try:
            cb()
        except Exception:
            pass


_CLEANUP_CALLBACKS: list = []


def register_compact_cleanup(callback) -> None:
    """注册压缩后清理回调。对应原版 registerCompactCleanup。"""
    _CLEANUP_CALLBACKS.append(callback)
