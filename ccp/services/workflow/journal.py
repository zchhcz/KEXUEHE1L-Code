"""Journal 持久化存储。对应原版 packages/workflow-engine/src/journalStore.ts。

每个 run 一个目录 <runsDir>/<runId>/,内含 journal.jsonl(每行一条 JournalEntry)。
- append(runId, entry):追加一行 JSON
- read(runId):读全部行,按 seq 排序返回(并行完成会乱序,read 重排为调用顺序)
- truncate(runId):删整个 run 目录(journal + script.js + state.json)

resume 时:journal 命中前缀的 agent() 调用直接回放缓存结果,不实际跑 agent。
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from ccp.services.workflow.types import JournalEntry


class JournalStore:
    """文件 journal 存储。"""

    def __init__(self, runs_dir: str | Path):
        self.runs_dir = Path(runs_dir)

    def _run_dir(self, run_id: str) -> Path:
        return self.runs_dir / run_id

    def _journal_path(self, run_id: str) -> Path:
        return self._run_dir(run_id) / "journal.jsonl"

    def append(self, run_id: str, entry: JournalEntry) -> None:
        """追加一条 journal 条目。对应原版 journalStore.append。"""
        path = self._journal_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "seq": entry.seq,
            "key": entry.key,
            "result": entry.result,
            "status": entry.status,
            "error": entry.error,
            # P5-15:持久化完整 agent 运行元数据供 resume 回放
            "usage": entry.usage or {},
            "model": entry.model,
            "tool_count": entry.tool_count,
            "token_count": entry.token_count,
        }
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")

    def read(self, run_id: str) -> list[JournalEntry]:
        """读全部条目,按 seq 排序。对应原版 journalStore.read。"""
        path = self._journal_path(run_id)
        if not path.exists():
            return []
        entries: list[JournalEntry] = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    entries.append(
                        JournalEntry(
                            seq=d.get("seq", 0),
                            key=d.get("key", ""),
                            result=d.get("result"),
                            status=d.get("status", "ok"),
                            error=d.get("error"),
                            # P5-15:回读完整元数据;旧 journal 缺这些字段时默认空/0/None
                            usage=d.get("usage") or {},
                            model=d.get("model"),
                            tool_count=d.get("tool_count", 0) or 0,
                            token_count=d.get("token_count", 0) or 0,
                        )
                    )
        except OSError:
            return []
        entries.sort(key=lambda e: e.seq)
        return entries

    def truncate(self, run_id: str) -> None:
        """删整个 run 目录(journal + script + state)。对应原版 journalStore.truncate。"""
        d = self._run_dir(run_id)
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)

    def script_path(self, run_id: str) -> Path:
        """内联脚本持久化路径。对应原版 <runsDir>/<runId>/script.js(Python 用 .py)。"""
        return self._run_dir(run_id) / "script.py"

    def persist_script(self, run_id: str, source: str) -> str | None:
        """持久化内联脚本。失败时降级(不中止 run)。对应原版 persistInlineScript。"""
        try:
            path = self.script_path(run_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
            return str(path)
        except OSError:
            return None
