"""命令注册与查找。对应原版 src/commands.ts 的 getCommands / getSlashCommand / isSlashCommand。"""

from __future__ import annotations

from typing import Iterable

from ccp.commands.base import Command, get_command_name, is_command_enabled

_REGISTRY: dict[str, Command] = {}


def register_command(cmd: Command) -> None:
    """注册命令(按 name 与 aliases 索引)。"""
    _REGISTRY[cmd.name] = cmd
    for alias in getattr(cmd, "aliases", []):
        _REGISTRY[alias] = cmd


def register_commands(cmds: Iterable[Command]) -> None:
    for c in cmds:
        register_command(c)


def get_commands(*, include_hidden: bool = False) -> list[Command]:
    """返回所有已注册命令(去重)。对应原版 getCommands。"""
    seen: set[str] = set()
    out: list[Command] = []
    for cmd in _REGISTRY.values():
        name = cmd.name
        if name in seen:
            continue
        seen.add(name)
        if not is_command_enabled(cmd):
            continue
        if cmd.is_hidden and not include_hidden:
            continue
        out.append(cmd)
    return out


def get_command(name: str) -> Command | None:
    """按 /name 查找命令。对应原版 getSlashCommand。"""
    key = name.lstrip("/")
    return _REGISTRY.get(key)


def is_slash_command(text: str) -> bool:
    """判断输入是否是斜杠命令。对应原版 isSlashCommand。"""
    if not text:
        return False
    stripped = text.strip()
    if not stripped.startswith("/"):
        return False
    name = stripped[1:].split()[0] if len(stripped) > 1 else ""
    if not name:
        return False
    return name in _REGISTRY


def _builtins_registered() -> bool:
    return any(c.loaded_from == "builtin" for c in _REGISTRY.values())


def register_builtins() -> None:
    """注册内置核心命令。对应原版 commands.ts 顶部的大 import 列表。"""
    if _builtins_registered():
        return
    from ccp.commands.builtin import build_builtin_commands
    from ccp.commands.builtin_extra import build_extra_commands

    register_commands(build_builtin_commands())
    register_commands(build_extra_commands())
