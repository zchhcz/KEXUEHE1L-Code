"""Grok 客户端配置。对应原版 src/services/api/grok/client.ts。

env:
- GROK_API_KEY 或 XAI_API_KEY(必需)
- GROK_BASE_URL(默认 https://api.x.ai/v1)
- API_TIMEOUT_MS(默认 600s)
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_GROK_BASE_URL = "https://api.x.ai/v1"
DEFAULT_TIMEOUT_S = 600.0


@dataclass
class GrokClientConfig:
    api_key: str
    base_url: str
    timeout_s: float = DEFAULT_TIMEOUT_S

    @property
    def chat_completions_url(self) -> str:
        base = self.base_url.rstrip("/")
        return f"{base}/chat/completions"


def get_grok_client_config() -> GrokClientConfig:
    api_key = os.environ.get("GROK_API_KEY") or os.environ.get("XAI_API_KEY", "")
    base_url = os.environ.get("GROK_BASE_URL", DEFAULT_GROK_BASE_URL)
    timeout_raw = os.environ.get("API_TIMEOUT_MS")
    try:
        timeout_s = float(timeout_raw) / 1000.0 if timeout_raw else DEFAULT_TIMEOUT_S
    except ValueError:
        timeout_s = DEFAULT_TIMEOUT_S
    return GrokClientConfig(api_key=api_key, base_url=base_url, timeout_s=timeout_s)


def build_headers(cfg: GrokClientConfig) -> dict[str, str]:
    return {
        "content-type": "application/json",
        "authorization": f"Bearer {cfg.api_key}",
        "user-agent": "kexuehe1l-code-python/2.8.3",
    }
