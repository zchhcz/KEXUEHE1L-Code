"""GrowthBook 特性开关。对应原版 src/services/analytics/growthbook.ts。

端口无 GrowthBook SDK,用离线默认值 + env 覆盖(CCP_FEATURE_FLAGS=flag1=1,flag2=0)。
原版各 tengu_* 标志的默认值按 spec:extract on / dream off / throttle=1 / skipIndex=false /
search-past-context off / non-interactive-extract off。
"""

from __future__ import annotations

import os

# 离线默认值(对应原版 GrowthBook flag 默认)
_DEFAULTS: dict[str, bool] = {
    "tengu_passport_quail": True,  # extractMemories
    "tengu_onyx_plover": False,  # autoDream
    "tengu_bramble_lintel": True,  # extract throttle=1(默认 on 表示走默认节流)
    "tengu_moth_copse": False,  # skipIndex
    "tengu_coral_fern": False,  # search-past-context
    "tengu_slate_thimble": False,  # non-interactive extract
}


def _parse_env_flags() -> dict[str, bool]:
    """CCP_FEATURE_FLAGS=flag1=1,flag2=0 -> {flag1: True, flag2: False}。"""
    raw = os.environ.get("CCP_FEATURE_FLAGS", "")
    out: dict[str, bool] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, _, v = part.partition("=")
        out[k.strip()] = v.strip().lower() in ("1", "true", "yes", "on")
    return out


def get_feature_flag(flag: str, default: bool | None = None) -> bool:
    """对应原版 growthbook.isOn(flag)。env 覆盖 > 默认。"""
    env_flags = _parse_env_flags()
    if flag in env_flags:
        return env_flags[flag]
    if default is not None:
        return default
    return _DEFAULTS.get(flag, False)


def is_feature_enabled(flag: str, default: bool | None = None) -> bool:
    return get_feature_flag(flag, default)
