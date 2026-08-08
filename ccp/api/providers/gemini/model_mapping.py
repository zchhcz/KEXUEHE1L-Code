"""Gemini model 映射。对应 @ant/model-provider/providers/gemini/modelMapping.ts。

与 openai/grok 不同:无默认映射表。必须配 GEMINI_MODEL 或 GEMINI_DEFAULT_{FAMILY}_MODEL,
否则抛错(Gemini 模型名与 Anthropic 无法自动对应)。
"""

from __future__ import annotations

import os
import re


def _model_family(model: str) -> str | None:
    if re.search(r"haiku", model, re.IGNORECASE):
        return "haiku"
    if re.search(r"opus", model, re.IGNORECASE):
        return "opus"
    if re.search(r"sonnet", model, re.IGNORECASE):
        return "sonnet"
    return None


def resolve_gemini_model(anthropic_model: str) -> str:
    """解析 Gemini 模型名。无默认映射,缺失则抛 RuntimeError。"""
    if os.environ.get("GEMINI_MODEL"):
        return os.environ["GEMINI_MODEL"]

    clean = re.sub(r"\[1m\]$", "", anthropic_model, flags=re.IGNORECASE)
    family = _model_family(clean)
    if not family:
        return clean

    env_var = f"GEMINI_DEFAULT_{family.upper()}_MODEL"
    val = os.environ.get(env_var)
    if val:
        return val

    shared_var = f"KEXUEHE1L_DEFAULT_{family.upper()}_MODEL"
    val = os.environ.get(shared_var)
    if val:
        return val

    raise RuntimeError(
        f"Gemini provider requires GEMINI_MODEL or {env_var} (or {shared_var} for "
        f"backward compatibility) to be configured."
    )
