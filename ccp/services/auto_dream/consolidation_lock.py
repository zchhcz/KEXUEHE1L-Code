"""整合锁。对应原版 src/services/autoDream/consolidationLock.ts。

锁文件 <memoryDir>/.consolidate-lock,内容=持有者 PID,mtime=lastConsolidatedAt。
"""

from __future__ import annotations

import os
import time
from pathlib import Path

HOLDER_STALE_S = 3600  # 1h
LOCK_NAME = ".consolidate-lock"


def _lock_path(memory_dir: str) -> Path:
    return Path(memory_dir) / LOCK_NAME


def read_last_consolidated_at(memory_dir: str) -> float:
    """对应原版 readLastConsolidatedAt:锁文件 mtime(秒),0 if 缺失。"""
    p = _lock_path(memory_dir)
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _is_process_running(pid: int) -> bool:
    """对应原版 isProcessRunning。跨平台 best-effort。"""
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            # Windows:tasklist 查 PID
            import subprocess

            r = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                capture_output=True, text=True, timeout=2,
            )
            return str(pid) in r.stdout
        else:
            os.kill(pid, 0)
            return True
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def try_acquire_consolidation_lock(memory_dir: str) -> float | None:
    """对应原版 tryAcquireConsolidationLock。返回 prior mtime(成功)或 None(被占用)。"""
    p = _lock_path(memory_dir)
    now = time.time()
    try:
        st = p.stat()
        # 未过期 -> 检查持有者是否存活
        if now - st.st_mtime < HOLDER_STALE_S:
            try:
                pid = int(p.read_text(encoding="utf-8").strip())
                if pid != os.getpid() and _is_process_running(pid):
                    return None
            except (ValueError, OSError):
                pass  # 无法解析 PID -> 抢占
        prior = st.st_mtime
    except OSError:
        prior = 0.0
    try:
        Path(memory_dir).mkdir(parents=True, exist_ok=True)
        p.write_text(str(os.getpid()), encoding="utf-8")
        # 重读确认赢
        got = p.read_text(encoding="utf-8").strip()
        if got != str(os.getpid()):
            return None
        return prior
    except OSError:
        return None


def record_consolidation(memory_dir: str) -> None:
    """对应原版 recordConsolidation:盖锁 mtime=now(手动 /dream 调用)。"""
    p = _lock_path(memory_dir)
    try:
        Path(memory_dir).mkdir(parents=True, exist_ok=True)
        p.write_text(str(os.getpid()), encoding="utf-8")
        now = time.time()
        os.utime(p, (now, now))
    except OSError:
        pass


def rollback_consolidation_lock(memory_dir: str, prior_mtime: float) -> None:
    """对应原版 rollbackConsolidationLock。auto_dream 失败时回退锁 mtime,否则
    锁 mtime 卡在 acquire 时刻(now),下次 _gate_open 的 24h 门控恒不通过。

    - prior_mtime == 0:acquire 前锁文件不存在 -> unlink 删除
    - prior_mtime > 0:acquire 前锁已存在 -> utime 回退到 prior_mtime
    """
    p = _lock_path(memory_dir)
    try:
        if prior_mtime <= 0:
            # acquire 前无锁文件,回退即删除
            p.unlink(missing_ok=True)
        else:
            # acquire 前已有锁(可能是 stale 锁被抢占),回退 mtime
            os.utime(p, (prior_mtime, prior_mtime))
    except OSError:
        pass


def list_sessions_touched_since(
    transcript_dir: str, since_s: float, exclude_session_id: str | None = None
) -> list[str]:
    """对应原版 listSessionsTouchedSince:transcript 目录中 mtime > since 的会话 id。

    P5-22 修复:exclude_session_id 排除当前会话(其 transcript mtime 恒新,会把计数
    虚高 +1,可能误过 session gate)。"""
    base = Path(transcript_dir)
    if not base.exists():
        return []
    out: list[str] = []
    for entry in base.iterdir():
        if not entry.is_file() or not entry.name.endswith(".jsonl"):
            continue
        if exclude_session_id and entry.stem == exclude_session_id:
            continue
        try:
            if entry.stat().st_mtime > since_s:
                out.append(entry.stem)
        except OSError:
            continue
    return out
