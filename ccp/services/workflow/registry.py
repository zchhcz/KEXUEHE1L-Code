"""命名工作流注册。对应原版 src/workflow/namedWorkflowCommands.ts + resolveNamedWorkflow。

.claude/workflows/<name>.py(原版 .ts/.js/.mjs,Python 端用 .py)。
每个命名工作流生成一个 /<name> 命令(prompt 型)。
"""

from __future__ import annotations

import os
from pathlib import Path

from ccp.services.workflow.script import sanitize_workflow_name


def workflows_dir(cwd: str) -> Path:
    """对应原版 <cwd>/.claude/workflows。"""
    return Path(cwd) / ".claude" / "workflows"


def resolve_named_workflow(cwd: str, name: str) -> tuple[str, Path] | None:
    """按 name 查找 .py(原版 .ts->.js->.mjs)。返回 (source, path) 或 None。

    含 containsPath 双重防护(名称已 sanitize 过,仍校验解析后路径在 workflows_dir 内)。
    """
    safe = sanitize_workflow_name(name)
    base = workflows_dir(cwd).resolve()
    candidate = (base / f"{safe}.py").resolve()
    # 防路径穿越
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    if candidate.exists():
        try:
            return candidate.read_text(encoding="utf-8"), candidate
        except OSError:
            return None
    return None


def list_named_workflows(cwd: str) -> list[str]:
    """列出 .claude/workflows/ 下所有 .py 文件名(去扩展名)。"""
    base = workflows_dir(cwd)
    if not base.exists():
        return []
    out: list[str] = []
    for entry in sorted(base.iterdir()):
        if entry.is_file() and entry.suffix == ".py" and not entry.name.startswith("_"):
            out.append(entry.stem)
    return out


def get_prompt_for_named_command(name: str, args: str = "") -> str:
    """对应原版 getPromptForCommand:生成调用 Workflow 工具的 prompt。"""
    msg = f'Run the "{name}" workflow now by calling the Workflow tool with name="{name}".'
    if args.strip():
        msg += f"\n\nArguments: {args.strip()}"
    return msg
