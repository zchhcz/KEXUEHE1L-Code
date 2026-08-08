"""配置 settings。对应原版 src/utils/config.js + src/utils/settings/。

8 层来源优先级(低->高):
  userSettings(~/.claude/settings.json) < projectSettings(.claude/settings.json)
  < localSettings(.claude/settings.local.json) < flagSettings(--settings)
  < policySettings(企业管理员) < cliArg(--allow/--deny) < command < session

P1 实现状态:仅合并前 3 层(user/project/local)。flagSettings(--settings 文件)
需 CLI 参数透传(待接入 cli/engine),policySettings(managed-settings.json)待接入
系统路径读取,cliArg/command/session 由运行时权限层(ccp/permissions)动态维护,
均未在此处静态合并。详见 get_initial_settings docstring。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _claude_home() -> Path:
    return Path(os.path.expanduser("~/.claude"))


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


@dataclass
class Settings:
    """对应原版 settings 结构。"""
    model: str | None = None
    permission_mode: str | None = None
    permissions: dict = field(default_factory=dict)  # {allow:[], deny:[], ask:[]}
    env: dict = field(default_factory=dict)
    additional_directories: list[str] = field(default_factory=list)
    language: str | None = None
    output_style: str | None = None
    include_co_authored_by: bool = True
    cleanup_period_days: int = 30
    auto_updates: bool = True
    # hooks 配置:{PreToolUse: [{matcher, hooks:[...]}, ...], ...}
    hooks: dict = field(default_factory=dict)
    # 原始字段兜底
    raw: dict = field(default_factory=dict)


def get_global_config() -> dict:
    """对应原版 getGlobalConfig。读 ~/.claude/config.json。"""
    return _read_json(_claude_home() / "config.json")


def get_user_settings() -> dict:
    return _read_json(_claude_home() / "settings.json")


def get_project_settings(cwd: str) -> dict:
    return _read_json(Path(cwd) / ".claude" / "settings.json")


def get_local_settings(cwd: str) -> dict:
    return _read_json(Path(cwd) / ".claude" / "settings.local.json")


def get_initial_settings(cwd: str | None = None) -> Settings:
    """合并所有来源的 settings。对应原版 getInitialSettings。

    P1 仅合并 3 层:userSettings < projectSettings < localSettings(后者覆盖前者)。
    未接入:flagSettings(--settings 文件,需 cli 透传路径参数)、
    policySettings(企业管理员 managed-settings.json,需系统路径读取)、
    cliArg(--allow/--deny)、command、session(后三者由运行时权限层动态维护)。
    """
    cwd = cwd or os.getcwd()
    user = get_user_settings()
    project = get_project_settings(cwd)
    local = get_local_settings(cwd)
    merged = merge_settings(user, project, local)

    settings = Settings(raw=merged)
    settings.model = merged.get("model") or os.environ.get("KEXUEHE1L_MODEL")
    perms = merged.get("permissions", {})
    # defaultMode 原版位于 permissions 内;C2 修复:原仅读 top-level defaultMode
    # 而 merge 时 permissions 分支丢弃非 allow/deny/ask 子键 -> 永远 None -> 卡 "default"
    settings.permission_mode = (
        perms.get("defaultMode") or merged.get("defaultMode") or merged.get("permissionMode") or "default"
    )
    settings.permissions = {
        "allow": perms.get("allow", []),
        "deny": perms.get("deny", []),
        "ask": perms.get("ask", []),
    }
    settings.env = merged.get("env", {})
    settings.additional_directories = merged.get("additionalDirectories", [])
    settings.language = merged.get("language")
    settings.output_style = merged.get("outputStyle")
    settings.hooks = merged.get("hooks", {}) or {}
    return settings


def merge_settings(*sources: dict) -> dict:
    """合并多来源 settings(后者覆盖前者)。对应原版多源合并。"""
    merged: dict = {}
    for src in sources:
        if not src:
            continue
        for k, v in src.items():
            if k == "permissions":
                base_perms = merged.setdefault("permissions", {})
                for pk, pv in v.items():
                    if pk in ("allow", "deny", "ask"):
                        base_perms.setdefault(pk, [])
                        base_perms[pk] = _merge_unique(base_perms[pk], pv)
                    else:
                        # defaultMode 等非列表子键透传(C2 修复:原仅迭代 allow/deny/ask
                        # 致 permissions.defaultMode 被静默丢弃)
                        base_perms[pk] = pv
            elif k == "env":
                base_env = merged.setdefault("env", {})
                base_env.update(v)
            elif k == "additionalDirectories":
                merged.setdefault(k, [])
                merged[k] = _merge_unique(merged[k], v)
            elif k == "hooks":
                # hooks 合并:同事件的 matchers 列表去重拼接(C12 修复:原直接 +
                # 不去重,user/project 同 matcher+command 的 hook 会注册执行两次)
                import json as _json

                base_hooks = merged.setdefault("hooks", {})
                for event, matchers in v.items():
                    base_hooks.setdefault(event, [])
                    for m in (matchers or []):
                        key = _json.dumps(m, sort_keys=True, ensure_ascii=False)
                        if not any(_json.dumps(x, sort_keys=True, ensure_ascii=False) == key for x in base_hooks[event]):
                            base_hooks[event].append(m)
            else:
                merged[k] = v
    return merged


def _merge_unique(a: list, b: list) -> list:
    out = list(a)
    for x in b:
        if x not in out:
            out.append(x)
    return out


def apply_env_from_settings(settings: Settings) -> None:
    """把 settings.env 注入 process.env。对应原版 Object.assign(process.env, ...)。

    C4 修复:原用条件赋值(`if k not in os.environ`)不覆盖已存在的 shell env,
    与原版语义相反(settings.env 应覆盖现有 env)。现改为直接覆盖。"""
    for k, v in settings.env.items():
        os.environ[k] = str(v)


def write_user_settings(updates: dict) -> None:
    """写回 ~/.claude/settings.json。"""
    path = _claude_home() / "settings.json"
    existing = _read_json(path)
    existing.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
