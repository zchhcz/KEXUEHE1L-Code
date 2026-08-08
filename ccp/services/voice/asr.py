"""豆包/ByteDance ASR HTTP 客户端。对应原版 src/voice/ 的 ASR provider。

env:DOUBAO_ASR_APP_ID + DOUBAO_ASR_ACCESS_TOKEN(+ 可选 DOUBAO_ASR_ENDPOINT)。
无凭证 -> is_asr_configured() False,transcribe 返回 None。
端口用同步 httpx POST form 上传音频;原版为 streaming WebSocket,此处用 one-shot HTTP。
"""

from __future__ import annotations

import io
import os


def is_asr_configured() -> bool:
    return bool(
        os.environ.get("DOUBAO_ASR_APP_ID")
        and os.environ.get("DOUBAO_ASR_ACCESS_TOKEN")
    )


def transcribe_audio(audio_bytes: bytes, *, format: str = "wav") -> str | None:
    """把音频字节发给豆包 ASR,返回识别文本。无凭证/失败返回 None。

    对应原版 voice ASR provider(豆包 streaming ASR;端口 one-shot HTTP 简化)。
    """
    if not is_asr_configured():
        return None
    try:
        import httpx
    except ImportError:
        return None
    app_id = os.environ["DOUBAO_ASR_APP_ID"]
    token = os.environ["DOUBAO_ASR_ACCESS_TOKEN"]
    endpoint = os.environ.get(
        "DOUBAO_ASR_ENDPOINT",
        "https://openspeech.bytedance.com/api/v1/asr",
    )
    try:
        with httpx.Client(timeout=30) as client:
            files = {"audio": (f"utt.{format}", io.BytesIO(audio_bytes), f"audio/{format}")}
            data = {"app_id": app_id, "access_token": token, "format": format}
            r = client.post(endpoint, files=files, data=data)
            r.raise_for_status()
            payload = r.json()
            # 豆包返回结构 {result: {text: "..."}} 或 {text: "..."};兼容
            if isinstance(payload, dict):
                if "result" in payload and isinstance(payload["result"], dict):
                    return payload["result"].get("text")
                return payload.get("text")
    except Exception:
        return None
    return None
