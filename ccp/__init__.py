"""KEXUEHE1LCode Python (ccp).

Python 实现的交互式 AI 编码助手 CLI（灵感源自 Claude Code）。五层架构（对应原版 src/）:
交互层(REPL) -> 编排层(QueryEngine) -> 核心循环(query) -> 工具层(tools) -> 通信层(api)。
"""

__version__ = "2.8.3"

# 构建期宏的运行时兜底(对应原版 cli.tsx 顶部的 globalThis.MACRO 兜底)
import os as _os

MACRO = {
    "VERSION": _os.environ.get("KEXUEHE1L_VERSION", __version__),
    "BUILD_TIME": "",
    "FEEDBACK_CHANNEL": "",
    "ISSUES_EXPLAINER": "",
    "NATIVE_PACKAGE_URL": "",
    "PACKAGE_URL": "",
    "VERSION_CHANGELOG": "",
}
