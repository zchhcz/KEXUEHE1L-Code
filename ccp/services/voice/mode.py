"""Voice 模式开关。对应原版 src/voice/voiceModeEnabled.ts。"""

from __future__ import annotations

import os

_VOICE_MODE = False  # 进程内状态(对应原版 voiceModeEnabled atom)


def is_voice_mode_enabled() -> bool:
    """对应原版 isVoiceModeEnabled。env KEXUEHE1L_VOICE_MODE 或进程内开关。"""
    global _VOICE_MODE
    if os.environ.get("KEXUEHE1L_VOICE_MODE", "").lower() in ("1", "true", "yes", "on"):
        return True
    return _VOICE_MODE


def set_voice_mode(enabled: bool) -> None:
    global _VOICE_MODE
    _VOICE_MODE = bool(enabled)
