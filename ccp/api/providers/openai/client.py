"""OpenAI 客户端配置。对应原版 src/services/api/openai/client.ts(getOpenAIClient)。

不依赖 openai SDK,用 httpx 直连 chat completions 端点。env:
- OPENAI_API_KEY(必需)
- OPENAI_BASE_URL(推荐,指向 OpenAI 兼容端点)
- OPENAI_ORG_ID / OPENAI_PROJECT_ID(可选)
- API_TIMEOUT_MS(默认 600s)
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_TIMEOUT_S = 600.0


@dataclass
class OpenAIClientConfig:
    api_key: str
    base_url: str  # 形如 https://api.openai.com/v1(或本地 /v1)
    org_id: str | None = None
    project_id: str | None = None
    timeout_s: float = DEFAULT_TIMEOUT_S

    @property
    def chat_completions_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"


def get_openai_client_config() -> OpenAIClientConfig:
    """构造 OpenAI 客户端配置(读 env)。"""
    api_key = os.environ.get("OPENAI_API_KEY", "")
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    timeout_raw = os.environ.get("API_TIMEOUT_MS")
    try:
        timeout_s = float(timeout_raw) / 1000.0 if timeout_raw else DEFAULT_TIMEOUT_S
    except ValueError:
        timeout_s = DEFAULT_TIMEOUT_S
    return OpenAIClientConfig(
        api_key=api_key,
        base_url=base_url,
        org_id=os.environ.get("OPENAI_ORG_ID"),
        project_id=os.environ.get("OPENAI_PROJECT_ID"),
        timeout_s=timeout_s,
    )


def build_headers(cfg: OpenAIClientConfig) -> dict[str, str]:
    """构造 OpenAI 请求头。"""
    headers = {
        "content-type": "application/json",
        "authorization": f"Bearer {cfg.api_key}",
        "user-agent": "kexuehe1l-code-python/2.8.3",
    }
    if cfg.org_id:
        headers["openai-organization"] = cfg.org_id
    if cfg.project_id:
        headers["openai-project"] = cfg.project_id
    return headers
