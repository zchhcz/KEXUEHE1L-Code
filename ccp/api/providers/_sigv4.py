"""纯 Python AWS SigV4 签名。对应原版 ``@anthropic-ai/bedrock-sdk`` 内置 SigV4(由 botocore 完成)。

不依赖 boto3/botocore,直接实现 AWS Signature Version 4,用于 Bedrock
``invoke-with-response-stream`` 的请求签名。算法见
https://docs.aws.amazon.com/general/latest/gr/sigv4-create-canonical-request.html
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import urllib.parse
from typing import Any


def _sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def sign_request(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | str,
    region: str,
    access_key: str,
    secret_key: str,
    session_token: str | None = None,
    service: str = "bedrock",
    timestamp: _dt.datetime | None = None,
) -> dict[str, str]:
    """对请求做 SigV4 签名,返回带 Authorization/x-amz-date 等头的完整 headers。

    headers: 调用方已有的头(如 content-type, host 由 url 推导);会被补全 host /
    x-amz-date / x-amz-content-sha256 / x-amz-security-token / Authorization。
    """
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname
    if parsed.port:
        host = f"{host}:{parsed.port}"
    path = parsed.path or "/"
    # 规范化 query string(按 key 排序,URL-encode)
    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    canonical_query = "&".join(
        f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(v, safe='')}"
        for k, v in sorted(query_pairs)
    )

    # 时间戳(AWS 用 UTC,ISO basic)
    if timestamp is None:
        timestamp = _dt.datetime.now(_dt.timezone.utc)
    amz_date = timestamp.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = timestamp.strftime("%Y%m%d")

    body_bytes = body.encode("utf-8") if isinstance(body, str) else body
    payload_hash = _sha256_hex(body_bytes)

    # 组装参与签名的 headers(host / x-amz-date / x-amz-content-sha256 必含,
    # session_token 若有则 x-amz-security-token)
    signing_headers: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    # 保留调用方传入的头(小写化),但 host/x-amz-* 以上面为准
    for k, v in headers.items():
        lk = k.lower()
        if lk in ("host", "x-amz-content-sha256", "x-amz-date", "x-amz-security-token", "authorization"):
            continue
        signing_headers[lk] = v
    if session_token:
        signing_headers["x-amz-security-token"] = session_token

    canonical_headers = "".join(
        f"{k}:{v.strip()}\n" for k, v in sorted(signing_headers.items())
    )
    signed_headers = ";".join(sorted(signing_headers.keys()))

    # 1. 规范请求
    canonical_request = (
        f"{method.upper()}\n{path}\n{canonical_query}\n"
        f"{canonical_headers}\n{signed_headers}\n{payload_hash}"
    )

    # 2. 待签字符串
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        f"{_sha256_hex(canonical_request)}"
    )

    # 3. 派生签名 key
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    # 4. Authorization 头
    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    out = dict(headers)
    out.update(signing_headers)
    out["Authorization"] = authorization
    return out


def resolve_aws_credentials() -> tuple[str, str, str | None] | None:
    """解析 AWS 凭证(仅 env 直传;不支持 profile/SSO -- 那需要 botocore)。

    返回 (access_key, secret_key, session_token|None)。缺失返回 None。
    """
    import os

    access_key = os.environ.get("AWS_ACCESS_KEY_ID")
    secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY")
    if access_key and secret_key:
        return access_key, secret_key, os.environ.get("AWS_SESSION_TOKEN")
    return None
