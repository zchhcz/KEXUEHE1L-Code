"""memdir 路径解析 + 启用门控。对应原版 src/memdir/paths.ts。

默认路径:`~/.claude/projects/<encoded-cwd>/memory/`(与 transcript 同级)。
入口:MEMORY.md。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

ENTRYPOINT_NAME = "MEMORY.md"


def _claude_home() -> Path:
    return Path(os.path.expanduser("~/.claude"))


def _encode_cwd(cwd: str) -> str:
    """与 session/storage.py 一致的 cwd 编码。"""
    encoded = cwd.replace("\\", "/").replace(":", "").replace("/", "-")
    return encoded.strip("-") or "default"


def _memory_base() -> Path:
    """对应原版 memoryBase(KEXUEHE1L_REMOTE_MEMORY_DIR env 或 ~/.claude)。"""
    env = os.environ.get("KEXUEHE1L_REMOTE_MEMORY_DIR")
    if env:
        return Path(env)
    return _claude_home()


@lru_cache(maxsize=64)
def get_auto_mem_path(cwd: str) -> str:
    """对应原版 getAutoMemPath。~/.claude/projects/<encoded-cwd>/memory/。

    优先级:KEXUEHE1L_COWORK_MEMORY_PATH_OVERRIDE env > settings.autoMemoryDirectory > 默认。
    """
    override = os.environ.get("KEXUEHE1L_COWORK_MEMORY_PATH_OVERRIDE")
    if override:
        return override.rstrip("/\\") + os.sep
    # settings.autoMemoryDirectory(可信来源由调用方/原版校验;端口简化:读 env)
    settings_dir = os.environ.get("CCP_AUTO_MEMORY_DIRECTORY")
    if settings_dir:
        p = os.path.expanduser(settings_dir)
        return p.rstrip("/\\") + os.sep
    base = _memory_base() / "projects" / _encode_cwd(cwd) / "memory"
    return str(base) + os.sep


def get_auto_mem_entrypoint(cwd: str) -> str:
    """对应原版 getAutoMemEntrypoint = <autoMemPath>/MEMORY.md。"""
    return os.path.join(get_auto_mem_path(cwd), ENTRYPOINT_NAME)


def is_auto_mem_path(absolute_path: str, cwd: str) -> bool:
    """对应原版 isAutoMemPath:路径是否在 memory 目录内(含目录本身)。

    用 normpath + 尾分隔符精确判定,避免 memory-evil / memory_secret 等同级目录
    误匹配--原 normpath 吃掉 memory 路径尾分隔符,startswith(.../memory) 会命中
    .../memory-evil(路径越界,见 Problem.md P5-4 安全漏洞)。"""
    try:
        mem = os.path.normpath(get_auto_mem_path(cwd))
        ap = os.path.normpath(absolute_path)
        return ap == mem or ap.startswith(mem + os.sep)
    except (TypeError, ValueError):
        return False


def is_auto_memory_enabled() -> bool:
    """对应原版 isAutoMemoryEnabled。默认 true;KEXUEHE1L_DISABLE_AUTO_MEMORY / SIMPLE 关闭。"""
    disable = os.environ.get("KEXUEHE1L_DISABLE_AUTO_MEMORY", "").lower()
    if disable in ("1", "true", "yes", "on"):
        return False
    if os.environ.get("KEXUEHE1L_SIMPLE"):
        return False
    return True


def ensure_memory_dir_exists(memory_dir: str) -> None:
    """对应原版 ensureMemoryDirExists(递归 mkdir,吞 EEXIST)。"""
    try:
        os.makedirs(memory_dir, exist_ok=True)
    except OSError:
        pass
