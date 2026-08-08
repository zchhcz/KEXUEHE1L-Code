"""Vertex AI。Anthropic-native:同 Anthropic 消息/工具格式,但端点+鉴权+响应封装不同。

对应原版 src/services/api/client.ts 的 ``KEXUEHE1L_USE_VERTEX`` 分支(AnthropicVertex SDK)。
- 端点:``{region}-aiplatform.googleapis.com/v1/projects/{pid}/locations/{region}/publishers/anthropic/models/{model}:streamRawPredict``
- 鉴权:GCP OAuth bearer(优先级:KEXUEHE1L_AUTH_TOKEN > gcloud 子进程 > 服务账号 JSON)
- 请求体:Anthropic 参数外层包 ``{"anthropic_version":"vertex-2023-10-16", ...}``,model 在 URL 路径
- 响应:streamRawPredict 返回流,每帧 ``{"body": "<base64 Anthropic 事件 JSON>"}``;解码即 Anthropic 事件
  (兼容个别网关直接回 raw SSE)
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
from typing import Any, AsyncIterator

from ccp.api.providers import base as ev

VERTEX_ANTHROPIC_VERSION = "vertex-2023-10-16"
DEFAULT_VERTEX_REGION = "us-east5"


async def query_model_vertex(
    *,
    api_messages: list[dict],
    system_prompt: list[str],
    tools,
    model: str,
    client_config,
    thinking_config: Any,
    options: dict,
    max_output_tokens_override: int | None = None,
    enable_prompt_caching: bool = True,
    signal: Any = None,
) -> AsyncIterator:
    """Vertex 流式查询,yield Anthropic SSE 事件。"""
    from ccp.api.claude import build_system_prompt_blocks, build_tool_schemas, _build_thinking_param
    from ccp.utils.model import get_max_output_tokens_for_model

    options = options or {}
    project_id = os.environ.get("KEXUEHE1L_VERTEX_PROJECT_ID") or os.environ.get("GOOGLE_CLOUD_PROJECT")
    region = (
        os.environ.get("CLOUD_ML_REGION")
        or os.environ.get("GOOGLE_CLOUD_LOCATION")
        or DEFAULT_VERTEX_REGION
    )
    if not project_id:
        yield ev.ev_error(500, "Vertex requires KEXUEHE1L_VERTEX_PROJECT_ID (or GOOGLE_CLOUD_PROJECT)")
        return

    # 构造 Anthropic 请求参数(复用 Anthropic 路径的组装逻辑)
    system_blocks = build_system_prompt_blocks(system_prompt, enable_prompt_caching)
    tool_schemas = await build_tool_schemas(tools)
    max_tokens = max_output_tokens_override or get_max_output_tokens_for_model(model)
    thinking_param = _build_thinking_param(thinking_config, model, max_tokens)

    body: dict[str, Any] = {
        "anthropic_version": VERTEX_ANTHROPIC_VERSION,
        "messages": api_messages,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if system_blocks:
        # vertex 接受 system 为字符串或数组;保持数组(Anthropic 原生)
        body["system"] = _system_to_vertex(system_blocks)
    if tool_schemas:
        body["tools"] = tool_schemas
    if thinking_param is not None:
        body["thinking"] = thinking_param
    temperature = options.get("temperature")
    if temperature is not None:
        body["temperature"] = temperature
    # P3 修复:原版 Vertex 不剥离 cache_control -- client.ts Vertex 分支(221-297)用
    # @anthropic-ai/vertex-sdk,零 cache_control 剥离;Anthropic 官方 Vertex 支持 prompt
    # caching。复刻原全局剥离是多轮全量计费的迁移误判,现对齐原版保留。
    # _strip_cache_control 函数保留供未来按模型条件剥离。

    url = (
        f"https://{region}-aiplatform.googleapis.com/v1/projects/{project_id}/"
        f"locations/{region}/publishers/anthropic/models/{model}:streamRawPredict"
    )

    token = _resolve_gcp_token()
    if not token:
        yield ev.ev_error(
            500,
            "Vertex GCP token not found: set KEXUEHE1L_AUTH_TOKEN, run `gcloud auth application-default login`, "
            "or set GOOGLE_APPLICATION_CREDENTIALS to a service account JSON.",
        )
        return

    headers = {
        "content-type": "application/json",
        "authorization": f"Bearer {token}",
        "user-agent": "kexuehe1l-code-python/2.8.3",
    }
    # P4 修复:补 anthropic-beta 头(interleaved-thinking 等),对应原版 getMergedBetas
    from ccp.api.claude import get_model_betas

    betas = get_model_betas(model)
    if betas:
        headers["anthropic-beta"] = ",".join(betas)
    # 叠加 client_config 的自定义头(如代理注入)
    for k, v in (client_config.custom_headers if client_config else {}).items():
        if k.lower() not in ("content-type", "authorization"):
            headers[k] = v

    import httpx

    timeout = float(options.get("timeout", 600.0))
    async with httpx.AsyncClient(timeout=timeout) as http:
        async with http.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code != 200:
                raw = await resp.aread()
                yield ev.ev_error(resp.status_code, raw.decode("utf-8", "replace"))
                return
            async for event in _iter_vertex_stream(resp):
                yield event


def _system_to_vertex(system_blocks: list[dict]) -> Any:
    """vertex system 既支持字符串也支持数组;若全是纯文本块则合并为字符串(更稳)。"""
    texts = [b.get("text", "") for b in system_blocks if b.get("type") == "text"]
    if texts and all("cache_control" not in b for b in system_blocks):
        return "\n\n".join(t for t in texts if t)
    return system_blocks


def _strip_cache_control(body: dict) -> None:
    """vertex/bedrock 无 ephemeral cache_control,剥除以免被拒。"""
    sysv = body.get("system")
    if isinstance(sysv, list):
        for b in sysv:
            if isinstance(b, dict):
                b.pop("cache_control", None)
    for t in body.get("tools", []) or []:
        if isinstance(t, dict):
            t.pop("cache_control", None)


async def _iter_vertex_stream(resp) -> AsyncIterator:
    """解析 streamRawPredict 流。每行 ``{"body":"<base64>"}`` -> base64 解码 -> JSON 事件。

    兼容直接回 raw SSE(``event:``/``data:``)的网关。P7 修复:原逐行独立判断,
    多行 SSE 事件被拆成两个 yield(event 行无 data,data 行无 type)。改为累积
    event/data 行到空行边界统一 flush(同 _sse.iter_sse 的累积逻辑)。
    """
    sse_event_type: str | None = None
    sse_data_lines: list[str] = []

    def _flush_sse() -> dict | None:
        nonlocal sse_event_type, sse_data_lines
        if not sse_data_lines and sse_event_type is None:
            return None
        data_str = "\n".join(sse_data_lines)
        payload: dict | None = None
        if data_str:
            try:
                obj = json.loads(data_str)
                payload = obj if isinstance(obj, dict) else {"type": sse_event_type or "raw", "raw": obj}
            except json.JSONDecodeError:
                payload = {"type": sse_event_type or "raw", "raw": data_str}
        elif sse_event_type:
            payload = {"type": sse_event_type}
        if payload and sse_event_type and "type" not in payload:
            payload["type"] = sse_event_type
        sse_event_type = None
        sse_data_lines = []
        return payload

    async for line in resp.aiter_lines():
        line = line.strip()
        if not line:
            # SSE 事件边界 -> flush
            if sse_event_type is not None or sse_data_lines:
                payload = _flush_sse()
                if payload:
                    yield payload
            continue
        if line.startswith("event:"):
            sse_event_type = line[len("event:"):].strip()
            continue
        if line.startswith("data:"):
            sse_data_lines.append(line[len("data:"):].strip())
            continue
        # 非 SSE 行:先 flush 残留 SSE(防网关混发)
        if sse_event_type is not None or sse_data_lines:
            payload = _flush_sse()
            if payload:
                yield payload
        # 裸 JSON 行(streamRawPredict base64 body)
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        b = obj.get("body") if isinstance(obj, dict) else None
        if b is None:
            continue
        if isinstance(b, str):
            # base64 编码的 Anthropic 事件 JSON
            try:
                decoded = base64.b64decode(b).decode("utf-8")
                yield json.loads(decoded)
            except Exception:
                continue
        elif isinstance(b, dict):
            yield b

    # 流末尾残留 SSE(无尾随空行的情况)
    if sse_event_type is not None or sse_data_lines:
        payload = _flush_sse()
        if payload:
            yield payload


def _resolve_gcp_token() -> str | None:
    """GCP OAuth bearer token。优先级:KEXUEHE1L_AUTH_TOKEN > gcloud > 服务账号 JSON。"""
    direct = os.environ.get("KEXUEHE1L_AUTH_TOKEN")
    if direct:
        return direct
    token = _token_from_gcloud()
    if token:
        return token
    return _token_from_service_account()


# 简易 token 缓存(进程内)
_TOKEN_CACHE: dict[str, Any] = {}


def _token_from_gcloud() -> str | None:
    """``gcloud auth print-access-token`` 子进程取 token。"""
    try:
        out = subprocess.run(
            ["gcloud", "auth", "print-access-token"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        # application-default 可能更合适
        try:
            out = subprocess.run(
                ["gcloud", "auth", "application-default", "print-access-token"],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
    if out.returncode == 0:
        return out.stdout.strip() or None
    return None


def _token_from_service_account() -> str | None:
    """服务账号 JSON(GOOGLE_APPLICATION_CREDENTIALS)-> RS256 JWT -> 换 access_token。

    依赖 ``cryptography``(纯 Python 可用)或 ``google.auth``;两者皆无则返回 None。
    """
    key_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not key_path or not os.path.exists(key_path):
        return None
    # 缓存命中
    cached = _TOKEN_CACHE.get("sa_token")
    if cached and cached.get("exp", 0) > _now_ts() + 60:
        return cached["token"]

    try:
        with open(key_path, encoding="utf-8") as f:
            sa = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if sa.get("type") != "service_account":
        return None

    assertion = _build_sa_jwt(sa)
    if not assertion:
        # 走 google-auth 兜底
        token = _token_via_google_auth(sa)
    else:
        token = _exchange_jwt_for_token(assertion)
    if token:
        _TOKEN_CACHE["sa_token"] = {"token": token, "exp": _now_ts() + 3500}
    return token


def _build_sa_jwt(sa: dict) -> str | None:
    """构造 Google OAuth 服务账号 JWT(RS256)。无 cryptography 则返回 None。"""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError:
        return None

    header = {"alg": "RS256", "typ": "JWT", "kid": sa.get("private_key_id")}
    now = _now_ts()
    claims = {
        "iss": sa["client_email"],
        "scope": "https://www.googleapis.com/auth/cloud-platform",
        "aud": "https://oauth2.googleapis.com/token",
        "exp": now + 3600,
        "iat": now,
    }
    import base64 as _b64

    def _b64url(raw: bytes) -> str:
        return _b64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode())
    )
    try:
        key = serialization.load_pem_private_key(
            sa["private_key"].encode(), password=None
        )
    except Exception:
        return None
    signature = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return signing_input + "." + _b64url(signature)


def _token_via_google_auth(sa: dict) -> str | None:
    """用 google-auth 库取 token(兜底)。"""
    try:
        import google.auth.transport.requests  # type: ignore
        from google.oauth2 import service_account  # type: ignore
    except ImportError:
        return None
    try:
        creds = service_account.Credentials.from_service_account_file(
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"],
            scopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
        creds.refresh(google.auth.transport.requests.Request())
        return creds.token
    except Exception:
        return None


def _exchange_jwt_for_token(assertion: str) -> str | None:
    """用 JWT 换 access_token(同步 httpx)。"""
    import httpx

    try:
        resp = httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
            timeout=15,
        )
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    try:
        return resp.json().get("access_token")
    except Exception:
        return None


def _now_ts() -> int:
    import time

    return int(time.time())
