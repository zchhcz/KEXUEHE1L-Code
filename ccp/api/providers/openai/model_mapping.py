"""OpenAI model 映射。对应原版 @ant/model-provider/providers/openai/modelMapping.ts。

Anthropic 模型名 -> OpenAI 模型名。优先级:
1. OPENAI_MODEL(全覆)
2. OPENAI_DEFAULT_{FAMILY}_MODEL(opus/sonnet/haiku)
3. KEXUEHE1L_DEFAULT_{FAMILY}_MODEL(向后兼容)
4. DEFAULT_MODEL_MAP
5. 透传原名
"""

from __future__ import annotations

import os
import re

DEFAULT_MODEL_MAP: dict[str, str] = {
    "claude-sonnet-4-20250514": "gpt-4o",
    "claude-sonnet-4-5-20250929": "gpt-4o",
    "claude-sonnet-4-6": "gpt-4o",
    "claude-opus-4-20250514": "o3",
    "claude-opus-4-1-20250805": "o3",
    "claude-opus-4-5-20251101": "o3",
    "claude-opus-4-6": "o3",
    "claude-haiku-4-5-20251001": "gpt-4o-mini",
    "claude-3-5-haiku-20241022": "gpt-4o-mini",
    "claude-3-7-sonnet-20250219": "gpt-4o",
    "claude-3-5-sonnet-20241022": "gpt-4o",
}


def _model_family(model: str) -> str | None:
    if re.search(r"haiku", model, re.IGNORECASE):
        return "haiku"
    if re.search(r"opus", model, re.IGNORECASE):
        return "opus"
    if re.search(r"sonnet", model, re.IGNORECASE):
        return "sonnet"
    return None


def resolve_openai_model(anthropic_model: str) -> str:
    """把 Anthropic 模型名解析为 OpenAI 模型名。"""
    if os.environ.get("OPENAI_MODEL"):
        return os.environ["OPENAI_MODEL"]

    clean = re.sub(r"\[1m\]$", "", anthropic_model)
    family = _model_family(clean)
    if family:
        env_val = os.environ.get(f"OPENAI_DEFAULT_{family.upper()}_MODEL")
        if env_val:
            return env_val
        env_val = os.environ.get(f"KEXUEHE1L_DEFAULT_{family.upper()}_MODEL")
        if env_val:
            return env_val
    return DEFAULT_MODEL_MAP.get(clean, clean)
