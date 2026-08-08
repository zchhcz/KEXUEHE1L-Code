"""API 错误类型与分类。对应原版 src/services/api/errors.ts。

- APIError: 基础错误(status/message/type)
- AuthenticationError(401)
- RateLimitError(429)
- APIConnectionError / APIConnectionTimeoutError
- 恢复性错误判定:
  - is_prompt_too_long(413 prompt-too-long)
  - is_max_output_tokens(stop_reason == 'max_tokens')
  - is_retryable(429/500/503/连接错误)
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class APIError(Exception):
    status: int
    message: str
    error_type: str = "api_error"
    request_id: str | None = None

    def __str__(self) -> str:
        return f"{self.error_type} ({self.status}): {self.message}"


class AuthenticationError(APIError):
    def __init__(self, message: str = "invalid api key"):
        super().__init__(status=401, message=message, error_type="authentication_error")


class PermissionDeniedError(APIError):
    def __init__(self, message: str = "permission denied"):
        super().__init__(status=403, message=message, error_type="permission_error")


class RateLimitError(APIError):
    def __init__(self, message: str = "rate limited"):
        super().__init__(status=429, message=message, error_type="rate_limit_error")


class APIConnectionError(APIError):
    def __init__(self, message: str = "connection error"):
        super().__init__(status=0, message=message, error_type="connection_error")


class APIConnectionTimeoutError(APIConnectionError):
    def __init__(self, message: str = "request timed out"):
        super().__init__(message=message)


class FallbackTriggeredError(Exception):
    """连续过载(529)后触发模型降级。对应原版 withRetry.ts::FallbackTriggeredError。

    主模型连续 MAX_529_RETRIES(3) 次 529 -> 若设了 fallback_model 则抛此错,
    query 主循环捕获后切换到 fallback_model 重试整轮流式。
    """

    def __init__(self, original_model: str, fallback_model: str) -> None:
        self.original_model = original_model
        self.fallback_model = fallback_model
        super().__init__(f"Model fallback triggered: {original_model} -> {fallback_model}")


# ============================================================================
# 错误分类  (对应原版 categorizeRetryableAPIError)
# ============================================================================
PROMPT_TOO_LONG_ERROR_MESSAGE = (
    "Prompt is too long: requested tokens count exceeds context window size."
)


def is_prompt_too_long_error(err: APIError | Exception) -> bool:
    """对应原版 isPromptTooLongMessage。413 或 message 含 prompt-too-long。"""
    if isinstance(err, APIError):
        if err.status == 413:
            return True
        if "prompt is too long" in err.message.lower() or "prompt-too-long" in err.error_type:
            return True
    msg = str(err).lower()
    return "prompt is too long" in msg


def is_retryable_error(err: APIError | Exception) -> bool:
    """对应原版 withRetry 的可重试判定。429/500/502/503/连接错误。"""
    if isinstance(err, (APIConnectionError, APIConnectionTimeoutError)):
        return True
    if isinstance(err, APIError):
        return err.status in (429, 500, 502, 503, 529)
    return False


def is_overloaded_error(err: APIError | Exception) -> bool:
    if isinstance(err, APIError):
        return err.status == 529 or "overloaded" in err.message.lower()
    return False


def make_api_error_from_response(status: int, body: dict) -> APIError:
    """从 HTTP 响应构造具体错误。"""
    err_obj = body.get("error") if isinstance(body, dict) else None
    msg = (err_obj or {}).get("message", "") if isinstance(err_obj, dict) else str(body)
    etype = (err_obj or {}).get("type", "api_error") if isinstance(err_obj, dict) else "api_error"
    if status == 401:
        return AuthenticationError(msg)
    if status == 403:
        return PermissionDeniedError(msg)
    if status == 429:
        return RateLimitError(msg)
    return APIError(status=status, message=msg, error_type=etype)
