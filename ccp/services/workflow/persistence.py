"""state.json 原子持久化 + 旧运行清理。对应原版 src/workflow/persistence.ts。

run_done 时:把终态 RunProgress 快照原子写 <runsDir>/<runId>/state.json。
cleanupOldRuns:裁剪到 KEEP_MAX_RUNS=50(无 state.json 的孤儿视为最旧,先裁)。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ccp.services.workflow.constants import KEEP_MAX_RUNS
from ccp.services.workflow.store import WorkflowStore
from ccp.services.workflow.types import RunDone, RunProgress


SCHEMA_VERSION = 1


def _state_path(runs_dir: str | Path, run_id: str) -> Path:
    return Path(runs_dir) / run_id / "state.json"


def write_run_state(runs_dir: str | Path, run: RunProgress) -> None:
    """原子写 state.json(write tmp -> os.replace)。对应原版 writeRunState。"""
    path = _state_path(runs_dir, run.run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "run": _serialize_run(run),
    }
    tmp = path.with_suffix(".json.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, default=str)
        os.replace(tmp, path)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _serialize_run(run: RunProgress) -> dict:
    return {
        "run_id": run.run_id,
        "workflow_name": run.workflow_name,
        "status": run.status,
        "phases": [{"title": p.title, "status": p.status, "agents": list(p.agents)} for p in run.phases],
        "token_count": run.token_count,
        "tool_count": run.tool_count,
        "updated_at": run.updated_at,
        "return_value": run.return_value,
        "error": run.error,
    }


def read_run_state(runs_dir: str | Path, run_id: str) -> dict | None:
    """容错读 state.json(缺失/解析失败/schemaVersion 不符 -> None)。"""
    path = _state_path(runs_dir, run_id)
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if payload.get("schemaVersion") != SCHEMA_VERSION:
        return None
    return payload.get("run")


def list_persisted_runs(runs_dir: str | Path, *, limit: int | None = None) -> list[dict]:
    """扫描子目录,按 updated_at desc 排序。对应原版 listPersistedRuns。"""
    base = Path(runs_dir)
    if not base.exists():
        return []
    out: list[dict] = []
    for entry in base.iterdir():
        if not entry.is_dir():
            continue
        st = read_run_state(runs_dir, entry.name)
        if st is None:
            # 孤儿(无 state.json):视为最旧,updated_at=0
            st = {"run_id": entry.name, "workflow_name": "(orphan)", "status": "unknown", "updated_at": 0}
        out.append(st)
    out.sort(key=lambda r: r.get("updated_at", 0), reverse=True)
    if limit is not None:
        out = out[:limit]
    return out


def cleanup_old_runs(runs_dir: str | Path, *, keep: int = KEEP_MAX_RUNS) -> int:
    """裁剪到 keep 个(孤儿先裁)。返回裁剪数。对应原版 cleanupOldRuns。"""
    import shutil

    base = Path(runs_dir)
    if not base.exists():
        return 0
    runs = list_persisted_runs(runs_dir)
    if len(runs) <= keep:
        return 0
    to_remove = runs[keep:]
    removed = 0
    for st in to_remove:
        d = base / st["run_id"]
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    return removed


def attach_persistence(runs_dir: str | Path, store: WorkflowStore) -> None:
    """订阅 store 的 transition:终态时写 state.json + cleanup。"""
    def on_transition(run: RunProgress, prev_status: str) -> None:
        if run.status in ("completed", "failed", "killed") and prev_status != run.status:
            try:
                write_run_state(runs_dir, run)
                cleanup_old_runs(runs_dir)
            except Exception:
                pass

    store.subscribe(on_transition)
