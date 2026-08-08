"""模型注册表与定价。对应原版 src/utils/model/model.ts + getModelStrings + modelCapabilities。

提供:
- 模型 ID 字符串(opus47 / sonnet46 / haiku45)
- 别名解析(opus/sonnet/haiku/default -> 具体 ID)
- 上下文窗口 / 最大输出 token / 最大输出 token 上限(escalation)
- 定价表(per 1M tokens,用于成本追踪)
- get_main_loop_model / parse_user_specified_model / render_model_name
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

# ============================================================================
# 模型 ID 字符串  (对应原版 getModelStrings)
# ============================================================================
OPUS_47 = "claude-opus-4-7"
SONNET_46 = "claude-sonnet-4-6"
HAIKU_45 = "claude-haiku-4-5-20251001"

MODEL_STRINGS = {
    "opus47": OPUS_47,
    "sonnet46": SONNET_46,
    "haiku45": HAIKU_45,
}


@dataclass(frozen=True)
class ModelInfo:
    id: str
    context_window: int = 200_000
    max_output_tokens: int = 8_000  # CAPPED_DEFAULT_MAX_TOKENS(slot 预留上限)
    max_output_tokens_upper_limit: int = 64_000  # escalation 上限
    # 定价(USD per 1M tokens)
    input_cost_per_m: float = 3.0
    output_cost_per_m: float = 15.0
    cache_read_cost_per_m: float = 0.30
    cache_creation_cost_per_m: float = 3.75


_REGISTRY: dict[str, ModelInfo] = {
    OPUS_47: ModelInfo(
        id=OPUS_47, context_window=200_000, max_output_tokens=8_000,
        max_output_tokens_upper_limit=64_000,
        input_cost_per_m=15.0, output_cost_per_m=75.0,
        cache_read_cost_per_m=1.50, cache_creation_cost_per_m=18.75,
    ),
    SONNET_46: ModelInfo(
        id=SONNET_46, context_window=200_000, max_output_tokens=8_000,
        max_output_tokens_upper_limit=64_000,
        input_cost_per_m=3.0, output_cost_per_m=15.0,
        cache_read_cost_per_m=0.30, cache_creation_cost_per_m=3.75,
    ),
    HAIKU_45: ModelInfo(
        id=HAIKU_45, context_window=200_000, max_output_tokens=8_000,
        max_output_tokens_upper_limit=64_000,
        input_cost_per_m=1.0, output_cost_per_m=5.0,
        cache_read_cost_per_m=0.10, cache_creation_cost_per_m=1.25,
    ),
}

# 别名 -> 模型 ID(对应原版 parseUserSpecifiedModel 的 tier 映射)
_ALIASES: dict[str, str] = {
    "opus": OPUS_47,
    "opusplan": OPUS_47,
    "sonnet": SONNET_46,
    "sonnetplan": SONNET_46,
    "haiku": HAIKU_45,
    "default": SONNET_46,
    "fast": HAIKU_45,
}

DEFAULT_MODEL = SONNET_46


def get_model_info(model: str) -> ModelInfo:
    """取模型信息;未知模型回退默认(上下文 200K)。"""
    return _REGISTRY.get(model) or ModelInfo(
        id=model,
        context_window=200_000,
        max_output_tokens=8_000,
        max_output_tokens_upper_limit=64_000,
    )


def is_known_model(model: str) -> bool:
    """模型是否在定价注册表内(C6:未知模型成本可能不准)。"""
    return model in _REGISTRY


def get_context_window(model: str) -> int:
    return get_model_info(model).context_window


def get_max_output_tokens_for_model(model: str) -> int:
    """对应原版 getMaxOutputTokensForModel。env KEXUEHE1L_MAX_OUTPUT_TOKENS 可覆盖。"""
    info = get_model_info(model)
    env_override = os.environ.get("KEXUEHE1L_MAX_OUTPUT_TOKENS")
    if env_override:
        try:
            v = int(env_override)
            if 1 <= v <= info.max_output_tokens_upper_limit:
                return v
        except ValueError:
            pass
    return info.max_output_tokens


def get_max_output_tokens_upper_limit(model: str) -> int:
    return get_model_info(model).max_output_tokens_upper_limit


# ============================================================================
# 模型解析  (对应原版 getMainLoopModel / parseUserSpecifiedModel / renderModelName)
# ============================================================================
def parse_user_specified_model(name: str | None) -> str:
    """把用户/设置的模型别名解析为具体 ID。对应原版 parseUserSpecifiedModel。"""
    if not name:
        return DEFAULT_MODEL
    key = name.strip().lower()
    if key in _ALIASES:
        return _ALIASES[key]
    # 已经是完整 ID
    return name


def get_main_loop_model() -> str:
    """主循环模型。优先级:env KEXUEHE1L_MODEL > 配置 setting > 默认。对应原版 getMainLoopModel。"""
    env_model = os.environ.get("KEXUEHE1L_MODEL")
    if env_model:
        return parse_user_specified_model(env_model)
    # 配置 setting 在 config 层注入 env,此处兜底默认
    return DEFAULT_MODEL


def get_small_fast_model(client_config: Any = None) -> str:
    """小快模型(haiku)。对应原版 getSmallFastModel。

    优先级:env KEXUEHE1L_SMALL_MODEL > HAIKU_45。若主模型是第三方(base_url 非
    anthropic.com,如本机 GLM 经方舟),haiku 不可达 -> 回退用主模型。
    复用 web_fetch.py 既有降级模式(P5 第 6 项 hooks prompt/agent 共用)。
    client_config 为可选 AnthropicClientConfig(取其 base_url 判第三方)。
    """
    model = os.environ.get("KEXUEHE1L_SMALL_MODEL") or HAIKU_45
    base_url = ""
    if client_config is not None:
        base_url = getattr(client_config, "base_url", "") or ""
    # 第三方 provider(env 或 base_url 指向非 anthropic.com)-> haiku 不可达,用主模型
    provider_env = os.environ.get("KEXUEHE1L_USE_OPENAI") or os.environ.get("KEXUEHE1L_BASE_URL")
    if (provider_env or base_url) and "anthropic.com" not in base_url:
        model = get_main_loop_model()
    return model


def render_model_name(model: str) -> str:
    """渲染展示名。对应原版 renderModelName。"""
    if model == OPUS_47:
        return "Opus 4.7"
    if model == SONNET_46:
        return "Sonnet 4.6"
    if model == HAIKU_45:
        return "Haiku 4.5"
    return model


def is_opus(model: str) -> bool:
    return "opus" in model.lower()


def is_haiku(model: str) -> bool:
    return "haiku" in model.lower()


# ============================================================================
# Provider 选择  (对应原版 src/utils/model/providers.ts getAPIProvider)
# ============================================================================
def get_api_provider() -> str:
    """返回当前 API provider。基于 settings.modelType 然后 env 变量。"""
    if os.environ.get("KEXUEHE1L_USE_BEDROCK"):
        return "bedrock"
    if os.environ.get("KEXUEHE1L_USE_VERTEX"):
        return "vertex"
    if os.environ.get("KEXUEHE1L_USE_FOUNDRY"):
        return "foundry"
    if os.environ.get("KEXUEHE1L_USE_OPENAI"):
        return "openai"
    if os.environ.get("KEXUEHE1L_USE_GEMINI"):
        return "gemini"
    if os.environ.get("KEXUEHE1L_USE_GROK"):
        return "grok"
    return "firstParty"
