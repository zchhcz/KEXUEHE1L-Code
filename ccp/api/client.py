"""Anthropic API 客户端配置。对应原版 src/services/api/client.ts 的 getAnthropicClient。

负责:
- 取 API key / OAuth token(优先级:env > 配置文件 > OAuth)
- base URL(env KEXUEHE1L_BASE_URL,默认 https://api.anthropic.com;第三方兼容服务改此项)
- 自定义请求头(KEXUEHE1L_CUSTOM_HEADERS / KEXUEHE1L_AUTH_TOKEN Bearer)
- 发起流式 POST /v1/messages
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
CLIENT_REQUEST_ID_HEADER = "x-client-request-id"


@dataclass
class AnthropicClientConfig:
    """对应原版 getAnthropicClient 的入参与 new Anthropic(clientConfig)。"""

    api_key: str | None = None
    auth_token: str | None = None  # OAuth Bearer(优先于 api_key)
    base_url: str = DEFAULT_BASE_URL
    custom_headers: dict[str, str] = field(default_factory=dict)
    source: str = "cli"
    # 非流式兜底超时(对应原版 getNonstreamingFallbackTimeoutMs)
    nonstreaming_timeout_ms: int = 300_000
    streaming_idle_timeout_ms: int = 90_000  # 90 秒主动空闲看门狗


def _get_anthropic_api_key() -> str | None:
    """取 API key。优先级:KEXUEHE1L_API_KEY > 配置(由 config 层注入 env)。"""
    return os.environ.get("KEXUEHE1L_API_KEY")


def _get_custom_headers() -> dict[str, str]:
    """解析 KEXUEHE1L_CUSTOM_HEADERS(每行 'Key: Value')与 KEXUEHE1L_AUTH_TOKEN。"""
    headers: dict[str, str] = {}
    env_headers = os.environ.get("KEXUEHE1L_CUSTOM_HEADERS")
    if env_headers:
        for line in env_headers.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            k, _, v = line.partition(":")
            headers[k.strip()] = v.strip()
    auth_token = os.environ.get("KEXUEHE1L_AUTH_TOKEN")
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    return headers


def get_anthropic_client(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    source: str = "cli",
    fetch_override: Any = None,
) -> AnthropicClientConfig:
    """构造客户端配置。对应原版 getAnthropicClient(provider-aware)。

    auth 优先级(firstParty):
      1. 显式传入 api_key
      2. KEXUEHE1L_AUTH_TOKEN(OAuth Bearer,优先于 api_key)
      3. KEXUEHE1L_API_KEY
    base_url 优先级:显式传入 > KEXUEHE1L_BASE_URL env > 默认。

    bedrock / vertex / foundry:走各自 provider 配置(对应原版 client.ts 的
    KEXUEHE1L_USE_BEDROCK/VERTEX/FOUNDRY 分支)。bedrock/vertex 的端点与请求体
    由各自 query 函数自行构造(读 env),此处仅返回带 source 标记的配置。
    """
    provider = _get_api_provider()
    custom = _get_custom_headers()

    if provider == "foundry":
        from ccp.api.providers.foundry import get_foundry_client_config

        cfg = get_foundry_client_config()
        # KEXUEHE1L_CUSTOM_HEADERS 叠加(foundry 自身的 Authorization 优先)
        cfg.custom_headers = {**custom, **cfg.custom_headers}
        return cfg

    if provider in ("bedrock", "vertex"):
        # bedrock/vertex query 函数自行读 env 构造端点+鉴权;此处仅提供 bearer 透传
        base = base_url or os.environ.get("KEXUEHE1L_BASE_URL") or DEFAULT_BASE_URL
        return AnthropicClientConfig(
            api_key=None,
            auth_token=os.environ.get("KEXUEHE1L_AUTH_TOKEN"),
            base_url=base.rstrip("/"),
            custom_headers=custom,
            source=provider,
        )

    # firstParty(默认)
    base = base_url or os.environ.get("KEXUEHE1L_BASE_URL") or DEFAULT_BASE_URL
    # 去掉末尾斜杠,拼接 /v1/messages 时再加
    base = base.rstrip("/")

    auth_token = os.environ.get("KEXUEHE1L_AUTH_TOKEN")
    resolved_key = api_key or _get_anthropic_api_key()

    # OAuth subscriber 优先用 token,不用 api key
    if auth_token:
        resolved_key = None  # Authorization 头已在 custom_headers 里

    return AnthropicClientConfig(
        api_key=resolved_key,
        auth_token=auth_token,
        base_url=base,
        custom_headers=custom,
        source=source,
    )


def _get_api_provider() -> str:
    from ccp.utils.model import get_api_provider

    return get_api_provider()


def build_request_headers(config: AnthropicClientConfig, *, inject_request_id: bool = True) -> dict[str, str]:
    """构造请求头。对应原版 fetchWithClientRequestId。"""
    import uuid as _uuid

    headers: dict[str, str] = {
        "content-type": "application/json",
        "anthropic-version": API_VERSION,
        "user-agent": "kexuehe1l-code-python/2.8.3",
    }
    if config.api_key:
        headers["x-api-key"] = config.api_key
    # 自定义头(含 Authorization Bearer)覆盖默认
    for k, v in config.custom_headers.items():
        headers[k] = v
    if inject_request_id and CLIENT_REQUEST_ID_HEADER not in headers:
        headers[CLIENT_REQUEST_ID_HEADER] = _uuid.uuid4().hex
    # auth nonce(对应原版 x-auth-nonce)
    nonce = os.environ.get("KEXUEHE1L_AUTH_NONCE")
    if nonce:
        headers["x-auth-nonce"] = nonce
    return headers


def messages_url(config: AnthropicClientConfig) -> str:
    """完整 messages 端点 URL。"""
    # 若 base_url 已含 /v1 则不再重复
    if config.base_url.endswith("/v1"):
        return f"{config.base_url}/messages"
    return f"{config.base_url}/v1/messages"
