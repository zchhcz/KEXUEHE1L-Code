"""事件元数据。对应原版 src/services/analytics/metadata.ts。"""

from __future__ import annotations

import os
import platform
import sys

from ccp import __version__

_METADATA: dict | None = None


def build_event_metadata() -> dict:
    """构造事件公共元数据(进程内缓存)。"""
    global _METADATA
    if _METADATA is not None:
        return _METADATA
    _METADATA = {
        "version": __version__,
        "python_version": sys.version.split()[0],
        "platform": platform.system(),
        "platform_release": platform.release(),
        "machine": platform.machine(),
        "is_ci": "true" if os.environ.get("CI") else "false",
    }
    return _METADATA
