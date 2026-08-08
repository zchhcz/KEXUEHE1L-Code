"""Bedrock(AWS)。Anthropic-native:同 Anthropic 消息/工具格式,但端点+鉴权+响应流不同。

对应原版 src/services/api/bedrockClient.ts + client.ts 的 ``KEXUEHE1L_USE_BEDROCK`` 分支。
- 端点:``https://bedrock-runtime.{region}.amazonaws.com/model/{modelId}/invoke-with-response-stream``
- 鉴权(三选一):
  1. ``AWS_BEARER_TOKEN_BEDROCK`` -> ``Authorization: Bearer``(Bedrock API key)
  2. 标准 AWS 凭证(env) -> 纯 Python SigV4 签名(见 _sigv4.py)
  3. ``KEXUEHE1L_SKIP_BEDROCK_AUTH`` + ``KEXUEHE1L_BASE_URL`` -> 代理透传,委托 _query_anthropic
- 请求体:Anthropic 参数外层包 ``{"anthropic_version":"bedrock-2023-05-31", ...}``,不带 stream
- 响应:AWS 事件流(二进制分帧)-> chunk 事件 payload 即 Anthropic 事件 JSON(见 _aws_event_stream.py)
"""

from __future__ import annotations

import json
import os
import urllib.parse
from typing import Any, AsyncIterator

from ccp.api.providers import base as ev

BEDROCK_ANTHROPIC_VERSION = "bedrock-2023-05-31"
DEFAULT_BEDROCK_REGION = "us-east-1"


async def query_model_bedrock(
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
    """Bedrock 流式查询,yield Anthropic SSE 事件。"""
    # 代理透传模式(skip_auth + 自定义 base_url 指向暴露 /v1/messages 的 bedrock 代理)
    if _is_env_truthy(os.environ.get("KEXUEHE1L_SKIP_BEDROCK_AUTH")) and os.environ.get("KEXUEHE1L_BASE_URL"):
        from ccp.api.claude import _query_anthropic

        async for e in _query_anthropic(
            api_messages=api_messages, system_prompt=system_prompt, tools=tools,
            model=model, client_config=client_config, thinking_config=thinking_config,
            options=options, max_output_tokens_override=max_output_tokens_override,
            enable_prompt_caching=enable_prompt_caching, signal=signal,
        ):
            yield e
        return

    from ccp.api.claude import build_system_prompt_blocks, build_tool_schemas, _build_thinking_param
    from ccp.utils.model import get_max_output_tokens_for_model

    from ccp.api.providers._aws_event_stream import frame_to_anthropic_event, try_parse_frame

    options = options or {}
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or DEFAULT_BEDROCK_REGION
    if model == _small_fast_model():
        region = os.environ.get("KEXUEHE1L_SMALL_FAST_MODEL_AWS_REGION") or region

    # 组装 Anthropic 请求体(复用 firstParty 的 system/tools/thinking 组装)
    system_blocks = build_system_prompt_blocks(system_prompt, enable_prompt_caching)
    tool_schemas = await build_tool_schemas(tools)
    max_tokens = max_output_tokens_override or get_max_output_tokens_for_model(model)
    thinking_param = _build_thinking_param(thinking_config, model, max_tokens)

    body: dict[str, Any] = {
        "anthropic_version": BEDROCK_ANTHROPIC_VERSION,
        "messages": api_messages,
        "max_tokens": max_tokens,
    }
    if system_blocks:
        body["system"] = system_blocks
    if tool_schemas:
        body["tools"] = tool_schemas
    if thinking_param is not None:
        body["thinking"] = thinking_param
    temperature = options.get("temperature")
    if temperature is not None:
        body["temperature"] = temperature
    # P3 修复:原版 Bedrock 不剥离 cache_control -- bedrockClient.ts 仅删 body.anthropic_beta
    # 字段(SDK bug workaround),client.ts Bedrock 分支(153-189)零 cache_control 剥离逻辑;
    # Anthropic 官方 Bedrock 支持 prompt caching(cache_control:{type:ephemeral})。复刻原
    # 全局剥离致多轮 system prompt + tools 不缓存、每轮全量计费,是迁移误判,现对齐原版保留。
    # _strip_cache_control 函数保留供未来按模型条件剥离(若某模型确不支持)。

    body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    url = (
        f"https://bedrock-runtime.{region}.amazonaws.com/model/"
        f"{urllib.parse.quote(model, safe='')}/invoke-with-response-stream"
    )

    # 鉴权
    bearer = os.environ.get("AWS_BEARER_TOKEN_BEDROCK")
    creds = None
    if not bearer and not _is_env_truthy(os.environ.get("KEXUEHE1L_SKIP_BEDROCK_AUTH")):
        from ccp.api.providers._sigv4 import resolve_aws_credentials

        creds = resolve_aws_credentials()

    # P8 修复:accept 应为 application/vnd.amazon.eventstream(流式响应),
    # 非 application/json(对应 @anthropic-ai/bedrock-sdk)
    headers = {"content-type": "application/json", "accept": "application/vnd.amazon.eventstream"}
    # P4 修复:补 anthropic-beta 头(interleaved-thinking 等),对应原版 getMergedBetas。
    # 必须在 SigV4 签名前加入,使其进入签名 headers
    from ccp.api.claude import get_model_betas

    betas = get_model_betas(model)
    if betas:
        headers["anthropic-beta"] = ",".join(betas)
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    elif creds:
        from ccp.api.providers._sigv4 import sign_request

        access_key, secret_key, session_token = creds
        headers = sign_request(
            method="POST", url=url, headers=headers, body=body_bytes,
            region=region, access_key=access_key, secret_key=secret_key,
            session_token=session_token, service="bedrock",
        )
    elif _is_env_truthy(os.environ.get("KEXUEHE1L_SKIP_BEDROCK_AUTH")):
        # skip_auth 但无自定义 base_url(测试/本地网关)
        pass
    else:
        yield ev.ev_error(
            500,
            "Bedrock auth not found: set AWS_BEARER_TOKEN_BEDROCK, AWS credentials (env), "
            "or KEXUEHE1L_SKIP_BEDROCK_AUTH (+ KEXUEHE1L_BASE_URL for a proxy).",
        )
        return

    import httpx

    timeout = float(options.get("timeout", 600.0))
    async with httpx.AsyncClient(timeout=timeout) as http:
        async with http.stream("POST", url, content=body_bytes, headers=headers) as resp:
            if resp.status_code != 200:
                raw = await resp.aread()
                yield ev.ev_error(resp.status_code, raw.decode("utf-8", "replace"))
                return
            # 增量解析 AWS 事件流
            buffer = bytearray()
            offset = 0
            async for chunk in resp.aiter_bytes():
                buffer.extend(chunk)
                # 反复从 offset 解析完整帧
                # P10 修复:原 bytes(buffer) 每次全量拷贝,长流 O(n²);
                # bytearray 支持 buffer 协议,struct.unpack_from/zlib.crc32 直接接受
                while True:
                    frame, next_offset = try_parse_frame(buffer, offset)
                    if frame is None:
                        break
                    event = frame_to_anthropic_event(frame)
                    if event is not None:
                        yield event
                    offset = next_offset
                # 回收已消费前缀,保留 offset 起点为 0
                if offset:
                    del buffer[:offset]
                    offset = 0


def _strip_cache_control(body: dict) -> None:
    """bedrock 无 ephemeral cache_control,剥除。"""
    sysv = body.get("system")
    if isinstance(sysv, list):
        for b in sysv:
            if isinstance(b, dict):
                b.pop("cache_control", None)
    for t in body.get("tools", []) or []:
        if isinstance(t, dict):
            t.pop("cache_control", None)


def _small_fast_model() -> str:
    from ccp.utils.model import HAIKU_45

    return HAIKU_45


def _is_env_truthy(val: str | None) -> bool:
    return (val or "").lower() in ("1", "true", "yes", "on")
