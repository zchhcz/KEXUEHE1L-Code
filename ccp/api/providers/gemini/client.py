"""Gemini 客户端配置。对应原版 src/services/api/gemini/client.ts。

env:
- GEMINI_API_KEY(必需)
- GEMINI_BASE_URL(默认 https://generativelanguage.googleapis.com/v1beta)
- API_TIMEOUT_MS(默认 600s)
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from ccp.api.providers.gemini.types import DEFAULT_GEMINI_BASE_URL

DEFAULT_TIMEOUT_S = 600.0


@dataclass
class GeminiClientConfig:
    api_key: str
    base_url: str
    timeout_s: float = DEFAULT_TIMEOUT_S

    def stream_url(self, model: str) -> str:
        base = self.base_url.rstrip("/")
        norm = model.lstrip("/")
        path = norm if norm.startswith("models/") else f"models/{norm}"
        return f"{base}/{path}:streamGenerateContent?alt=sse"


def get_gemini_client_config() -> GeminiClientConfig:
    api_key = os.environ.get("GEMINI_API_KEY", "")
    base_url = os.environ.get("GEMINI_BASE_URL", DEFAULT_GEMINI_BASE_URL)
    timeout_raw = os.environ.get("API_TIMEOUT_MS")
    try:
        timeout_s = float(timeout_raw) / 1000.0 if timeout_raw else DEFAULT_TIMEOUT_S
    except ValueError:
        timeout_s = DEFAULT_TIMEOUT_S
    return GeminiClientConfig(api_key=api_key, base_url=base_url, timeout_s=timeout_s)


def build_headers(cfg: GeminiClientConfig) -> dict[str, str]:
    return {
        "content-type": "application/json",
        "x-goog-api-key": cfg.api_key,
        "user-agent": "kexuehe1l-code-python/2.8.3",
    }
