"""Grok model 映射。对应原版 @ant/model-provider/providers/grok/modelMapping.ts。

Anthropic 模型名 -> Grok 模型名。优先级:
1. GROK_MODEL(全覆)
2. GROK_MODEL_MAP(JSON,family->model)
3. GROK_DEFAULT_{FAMILY}_MODEL
4. KEXUEHE1L_DEFAULT_{FAMILY}_MODEL
5. DEFAULT_MODEL_MAP(精确名)
6. DEFAULT_FAMILY_MAP(family)
7. 透传原名
"""

from __future__ import annotations

import json
import os
import re

DEFAULT_MODEL_MAP: dict[str, str] = {
    "claude-sonnet-4-20250514": "grok-3-mini-fast",
    "claude-sonnet-4-5-20250929": "grok-3-mini-fast",
    "claude-sonnet-4-6": "grok-3-mini-fast",
    "claude-opus-4-20250514": "grok-4.20-reasoning",
    "claude-opus-4-1-20250805": "grok-4.20-reasoning",
    "claude-opus-4-5-20251101": "grok-4.20-reasoning",
    "claude-opus-4-6": "grok-4.20-reasoning",
    "claude-haiku-4-5-20251001": "grok-3-mini-fast",
    "claude-3-5-haiku-20241022": "grok-3-mini-fast",
    "claude-3-7-sonnet-20250219": "grok-3-mini-fast",
    "claude-3-5-sonnet-20241022": "grok-3-mini-fast",
}

DEFAULT_FAMILY_MAP: dict[str, str] = {
    "opus": "grok-4.20-reasoning",
    "sonnet": "grok-3-mini-fast",
    "haiku": "grok-3-mini-fast",
}


def _model_family(model: str) -> str | None:
    if re.search(r"haiku", model, re.IGNORECASE):
        return "haiku"
    if re.search(r"opus", model, re.IGNORECASE):
        return "opus"
    if re.search(r"sonnet", model, re.IGNORECASE):
        return "sonnet"
    return None


def _user_model_map() -> dict[str, str] | None:
    raw = os.environ.get("GROK_MODEL_MAP")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return None


def resolve_grok_model(anthropic_model: str) -> str:
    """把 Anthropic 模型名解析为 Grok 模型名。"""
    if os.environ.get("GROK_MODEL"):
        return os.environ["GROK_MODEL"]

    clean = re.sub(r"\[1m\]$", "", anthropic_model)
    family = _model_family(clean)

    user_map = _user_model_map()
    if user_map and family and user_map.get(family):
        return user_map[family]

    if family:
        env_val = os.environ.get(f"GROK_DEFAULT_{family.upper()}_MODEL")
        if env_val:
            return env_val
        env_val = os.environ.get(f"KEXUEHE1L_DEFAULT_{family.upper()}_MODEL")
        if env_val:
            return env_val

    if DEFAULT_MODEL_MAP.get(clean):
        return DEFAULT_MODEL_MAP[clean]
    if family and DEFAULT_FAMILY_MAP.get(family):
        return DEFAULT_FAMILY_MAP[family]
    return clean
