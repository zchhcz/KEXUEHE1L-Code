"""MCP server 配置加载。对应原版 src/services/mcp/config.ts + types.ts。

配置来源(合并优先级低->高):
  user(~/.claude.json 的 mcpServers) < project(.mcp.json,cwd 向上遍历,近覆盖远) < local

.mcp.json 形状:
  {"mcpServers": {"name": {"type?","command","args","env"} | {"type":"sse|http","url","headers?"}}}
无 type 默认 stdio(back-compat)。

env 展开:${VAR} in command/args/env/url/headers;缺失 var 报 warning。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


@dataclass
class McpServerConfig:
    """单个 server 配置(归一化)。对应原版 McpServerConfigSchema 子集。"""
    name: str
    type: str = "stdio"  # stdio | sse | http | ws
    # stdio
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict = field(default_factory=dict)
    # remote
    url: str | None = None
    headers: dict = field(default_factory=dict)
    headers_helper: str | None = None
    scope: str = "project"  # 来源
    missing_vars: list[str] = field(default_factory=list)

    def to_transport_config(self) -> dict:
        """转为 transport 构建用的 config 字典。"""
        cfg: dict[str, Any] = {"type": self.type}
        if self.type == "stdio":
            cfg["command"] = self.command
            cfg["args"] = list(self.args)
            cfg["env"] = dict(self.env)
        else:
            cfg["url"] = self.url
            cfg["headers"] = dict(self.headers)
        return cfg


def load_mcp_configs(cwd: str | None = None) -> dict[str, McpServerConfig]:
    """加载并合并 MCP 配置。对应原版 getClaudeCodeMcpConfigs(简化:无 enterprise/plugin)。

    合并优先级(低->高):user < project < local。后者覆盖前者同名。
    """
    cwd = cwd or os.getcwd()
    merged: dict[str, McpServerConfig] = {}

    # user scope: ~/.claude.json 的 mcpServers
    user_cfg = _read_json(Path.home() / ".claude.json")
    user_servers = (user_cfg.get("mcpServers") or {}) if isinstance(user_cfg, dict) else {}
    for name, raw in user_servers.items():
        cfg = _parse_server(name, raw, scope="user")
        if cfg:
            merged[name] = cfg

    # project scope: .mcp.json(cwd 向上遍历到根,root->cwd 近覆盖远)
    for mcpjson in _walk_mcp_json(cwd):
        project_cfg = _read_json(mcpjson)
        project_servers = (project_cfg.get("mcpServers") or {}) if isinstance(project_cfg, dict) else {}
        # 从父目录向子目录,近覆盖远
        for name, raw in project_servers.items():
            cfg = _parse_server(name, raw, scope="project")
            if cfg:
                merged[name] = cfg

    # local scope: project 本地 settings 的 mcpServers
    local_cfg = _read_json(Path(cwd) / ".claude" / "settings.local.json")
    local_servers = (local_cfg.get("mcpServers") or {}) if isinstance(local_cfg, dict) else {}
    for name, raw in local_servers.items():
        cfg = _parse_server(name, raw, scope="local")
        if cfg:
            merged[name] = cfg

    return merged


def _walk_mcp_json(cwd: str) -> list[Path]:
    """从 cwd 向上遍历到文件系统根,收集 .mcp.json(父->子序,近覆盖远)。"""
    found: list[Path] = []
    parts = Path(cwd).resolve().parts
    for i in range(len(parts), 0, -1):
        d = Path(*parts[:i])
        candidate = d / ".mcp.json"
        if candidate.is_file():
            found.append(candidate)
    # found 当前是 父->子;反转使近覆盖远(父先,子后)
    return list(reversed(found))


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _parse_server(name: str, raw: dict, scope: str) -> McpServerConfig | None:
    """解析单个 server 配置 + env 展开。对应原版 parseMcpConfigFromFilePath + expandEnvVars。"""
    if not isinstance(raw, dict):
        return None
    stype = (raw.get("type") or "stdio").lower()
    cfg = McpServerConfig(name=name, type=stype, scope=scope)
    missing: list[str] = []

    if stype == "stdio":
        cfg.command = _expand_env(str(raw.get("command", "")), missing)
        cfg.args = [_expand_env(str(a), missing) for a in raw.get("args", [])]
        env = raw.get("env") or {}
        cfg.env = {k: _expand_env(str(v), missing) for k, v in env.items()}
    elif stype in ("sse", "http", "ws"):
        cfg.url = _expand_env(str(raw.get("url", "")), missing)
        headers = raw.get("headers") or {}
        cfg.headers = {k: _expand_env(str(v), missing) for k, v in headers.items()}
        cfg.headers_helper = raw.get("headersHelper")
    else:
        return None

    cfg.missing_vars = missing
    return cfg


def _expand_env(value: str, missing: list[str]) -> str:
    """展开 ${VAR} / $VAR。缺失 var 记入 missing 并留空。对应原版 expandEnvVars。"""
    def repl(m: re.Match) -> str:
        var = m.group(1) or m.group(2)
        val = os.environ.get(var)
        if val is None:
            if var not in missing:
                missing.append(var)
            return ""
        return val

    return ENV_VAR_RE.sub(repl, value)
