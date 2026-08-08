"""Foundry(Azure AI Foundry)。Anthropic-native:同请求/响应格式,仅换端点+鉴权。

对应原版 src/services/api/client.ts 的 ``KEXUEHE1L_USE_FOUNDRY`` 分支(AnthropicFoundry SDK)。
端点 ``https://{resource}.services.ai.azure.com/anthropic`` -> 复用 ``/v1/messages`` 路径,
故走 ``_query_anthropic``,仅需构造带 Azure 端点 + Bearer key 的 client_config。

env:
- ``KEXUEHE1L_FOUNDRY_RESOURCE``:Azure 资源名(拼 base_url)
- ``KEXUEHE1L_FOUNDRY_BASE_URL``:直接给完整 base(优先于 resource)
- ``KEXUEHE1L_FOUNDRY_API_KEY``:API key -> ``Authorization: Bearer``
- ``KEXUEHE1L_SKIP_FOUNDRY_AUTH``:代理模式,不发 auth(指向自建 gateway)
"""

from __future__ import annotations

import os

from ccp.api.client import AnthropicClientConfig

DEFAULT_FOUNDRY_HOST_SUFFIX = "services.ai.azure.com"


def get_foundry_client_config() -> AnthropicClientConfig:
    """构造 Foundry 客户端配置。"""
    base = os.environ.get("KEXUEHE1L_FOUNDRY_BASE_URL")
    if not base:
        resource = os.environ.get("KEXUEHE1L_FOUNDRY_RESOURCE")
        if not resource:
            raise RuntimeError(
                "Foundry provider requires KEXUEHE1L_FOUNDRY_RESOURCE or "
                "KEXUEHE1L_FOUNDRY_BASE_URL"
            )
        base = f"https://{resource}.{DEFAULT_FOUNDRY_HOST_SUFFIX}"
    # base_url 形如 https://<resource>.services.ai.azure.com/anthropic
    # 去掉末尾斜杠;若未含 /anthropic 则补上(messages_url 拼 /v1/messages)
    base = base.rstrip("/")
    if not base.endswith("/anthropic"):
        base = base + "/anthropic"

    custom_headers: dict[str, str] = {}
    api_key = os.environ.get("KEXUEHE1L_FOUNDRY_API_KEY")
    skip_auth = _is_env_truthy(os.environ.get("KEXUEHE1L_SKIP_FOUNDRY_AUTH"))
    if api_key and not skip_auth:
        custom_headers["Authorization"] = f"Bearer {api_key}"
    # KEXUEHE1L_CUSTOM_HEADERS 仍可叠加(由 _get_custom_headers 在 get_anthropic_client 合并)

    return AnthropicClientConfig(
        api_key=None,  # 走 Authorization Bearer,不用 x-api-key
        auth_token=api_key,
        base_url=base,
        custom_headers=custom_headers,
        source="foundry",
    )


def _is_env_truthy(val: str | None) -> bool:
    return (val or "").lower() in ("1", "true", "yes", "on")
