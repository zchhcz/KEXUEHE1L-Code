"""Windows 路径 POSIX 转换 + Git Bash 检测。对应原版 src/utils/windowsPaths.ts + hooks Git Bash 解析。

移植原版 windowsPathToPosixPath(纯 JS 正则转换,无 cygpath shell-out)+ findGitBash
(hooks/ba­shProvider 在 Windows 用 Git Bash 执行 shell command 的前置检测)。
"""

from __future__ import annotations

import os
import re
from functools import lru_cache

# Windows 盘符路径:C:\ 或 C:/
_DRIVE_RE = re.compile(r"^([A-Za-z]):[/\\]")


@lru_cache(maxsize=500)
def windows_path_to_posix_path(p: str) -> str:
    """Windows 路径转 POSIX(Git Bash / MSYS2 风格)。

    纯正则转换,无 cygpath shell-out(对齐原版 windowsPathToPosixPath):
    - UNC: \\\\server\\share -> //server/share
    - 盘符: C:\\Users\\foo -> /c/Users/foo  (C:/Users/foo 同样处理)
    - 已是 POSIX 或相对: 仅翻反斜杠为正斜杠

    idempotent:对已是 POSIX 的路径不再变(/c/Users/foo 仍 /c/Users/foo)。
    """
    if not p:
        return p
    # UNC 路径:\\server\share -> //server/share
    if p.startswith("\\\\"):
        return p.replace("\\", "/")
    # 盘符路径:C:\Users\foo -> /c/Users/foo
    m = _DRIVE_RE.match(p)
    if m:
        drive = m.group(1).lower()
        return "/" + drive + p[2:].replace("\\", "/")
    # 已是 POSIX 或相对路径:翻反斜杠
    return p.replace("\\", "/")


# Git Bash 常见安装路径(用于 PATH 找不到时回退扫描)
_GIT_BASH_CANDIDATES = [
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files\Git\usr\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
    r"C:\ProgramData\Git\bin\bash.exe",
]


def find_git_bash() -> str | None:
    """查找 Git Bash 可执行路径。返回 None 表示未找到(回退 cmd.exe)。

    查找顺序(对齐原版 resolveBashPath 语义):
    1. env KEXUEHE1L_GIT_BASH_PATH(用户显式指定,最高优先级)
    2. PATH 中的 bash(标准 PATH 解析)
    3. 常见安装路径扫描
    """
    env_path = os.environ.get("KEXUEHE1L_GIT_BASH_PATH") or os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if env_path and os.path.isfile(env_path):
        return env_path

    # PATH 解析(shutil.which 跨平台)
    try:
        import shutil

        which = shutil.which("bash")
        if which:
            return which
    except Exception:
        pass

    # 常见路径扫描
    for cand in _GIT_BASH_CANDIDATES:
        if os.path.isfile(cand):
            return cand

    return None