"""重试 + 非流式兜底。对应原版 src/services/api/withRetry.ts。

- with_retry: 对可恢复错误(429/500/503/连接错误)指数退避重试
- 非流式兜底: 流式失败后降级为非流式 messages.create(对应原版 executeNonStreamingRequest)
"""

from __future__ import annotations

import asyncio
import random
from typing import Any, AsyncIterator, Callable

from ccp.api.client import AnthropicClientConfig, build_request_headers, messages_url
from ccp.api.errors import (
    APIConnectionError,
    APIConnectionTimeoutError,
    APIError,
    FallbackTriggeredError,
    is_overloaded_error,
    is_retryable_error,
    make_api_error_from_response,
)

# 连续过载(529)上限 -> 触发降级(对应原版 MAX_529_RETRIES)
MAX_529_RETRIES = 3
# 529 硬上限(无 fallback_model 时):达到即抛错,避免 while True 无限重试
# (对应原版 withRetry 的 max_retries 总体上限;见 Problem.md N2)。fallback
# 会在 MAX_529_RETRIES(3) 先触发;无 fallback 时退化到本硬上限抛 APIError,
# 交 query() 的 except APIError 处理。
MAX_529_TOTAL_RETRIES = 6


def _backoff_ms(attempt: int) -> int:
    """指数退避 + 抖动(对应原版 retryParams 的 backoff)。base 0.5s,上限 60s。"""
    base = min(500 * (2 ** attempt), 60_000)
    return base + random.randint(0, 250)


async def stream_messages_with_retry(
    config: AnthropicClientConfig,
    params: dict,
    *,
    max_retries: int = 4,
    on_attempt: Callable[[int], None] | None = None,
    timeout: float | None = None,
    fallback_model: str | None = None,
    original_model: str | None = None,
) -> AsyncIterator:
    """带重试的流式请求。对应原版 withStreamingVCR + withRetry。

    可恢复错误:429(限流)/529(过载)/500/502/503/连接错误 -> 指数退避重试。
    不可恢复错误:401/403/400 -> 立即抛出。
    连续 MAX_529_RETRIES(3) 次 529 + 设了 fallback_model -> 抛 FallbackTriggeredError。
    """
    import httpx

    last_err: Exception | None = None
    consecutive_529 = 0
    for attempt in range(max_retries + 1):
        if on_attempt:
            on_attempt(attempt)
        headers = build_request_headers(config)
        url = messages_url(config)
        try:
            async with httpx.AsyncClient(timeout=timeout or 600.0) as client:
                async with client.stream(
                    "POST", url, json={**params, "stream": True}, headers=headers
                ) as response:
                    if response.status_code != 200:
                        body = await _safe_read(response)
                        err = make_api_error_from_response(response.status_code, body)
                        # 529 连续上限 -> 降级
                        if is_overloaded_error(err):
                            consecutive_529 += 1
                            if (consecutive_529 >= MAX_529_RETRIES
                                    and fallback_model and original_model):
                                raise FallbackTriggeredError(original_model, fallback_model)
                        if is_retryable_error(err) and attempt < max_retries:
                            last_err = err
                            await asyncio.sleep(_backoff_ms(attempt) / 1000)
                            continue
                        raise err
                    # 成功:逐行 yield SSE 事件
                    async for line in response.aiter_lines():
                        yield line
                    return
        except FallbackTriggeredError:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as e:
            last_err = APIConnectionTimeoutError(str(e)) if "timeout" in str(e).lower() else APIConnectionError(str(e))
            if attempt < max_retries:
                await asyncio.sleep(_backoff_ms(attempt) / 1000)
                continue
            raise last_err from e
        except APIError:
            raise
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < max_retries:
                await asyncio.sleep(_backoff_ms(attempt) / 1000)
                continue
            raise
    if last_err:
        raise last_err


async def _safe_read(response) -> dict:
    """安全读取错误响应体为 JSON。"""
    try:
        text = await response.aread()
        import json
        return json.loads(text)
    except Exception:
        return {}


async def non_streaming_request(
    config: AnthropicClientConfig,
    params: dict,
    *,
    max_retries: int = 4,
    on_attempt: Callable[[int], None] | None = None,
) -> dict:
    """非流式兜底请求。对应原版 executeNonStreamingRequest / anthropic.beta.messages.create。

    流式失败时降级为非流式,返回完整 message dict。
    """
    import httpx

    last_err: Exception | None = None
    timeout = config.nonstreaming_timeout_ms / 1000
    for attempt in range(max_retries + 1):
        if on_attempt:
            on_attempt(attempt)
        headers = build_request_headers(config)
        url = messages_url(config)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, json=params, headers=headers)
            if response.status_code == 200:
                return response.json()
            body = {}
            try:
                body = response.json()
            except Exception:
                pass
            err = make_api_error_from_response(response.status_code, body)
            if is_retryable_error(err) and attempt < max_retries:
                last_err = err
                await asyncio.sleep(_backoff_ms(attempt) / 1000)
                continue
            raise err
        except APIError:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as e:
            last_err = APIConnectionError(str(e))
            if attempt < max_retries:
                await asyncio.sleep(_backoff_ms(attempt) / 1000)
                continue
            raise last_err from e
    raise last_err  # type: ignore[misc]
