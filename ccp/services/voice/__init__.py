"""Voice Mode 子系统。对应原版 src/voice/ + packages/audio-capture-napi/。

语音输入:音频捕获 -> ASR(豆包/ByteDance) -> 文本 -> REPL 输入。
音频捕获为平台原生(原版 audio-capture-napi),端口用 sounddevice(若可用)否则 no-op。
ASR 经豆包 HTTP API(env 门控:DOUBAO_ASR_APP_ID + DOUBAO_ASR_ACCESS_TOKEN)。

模块:
- mode.py       voiceModeEnabled 开关
- capture.py    音频捕获接口(abstract + sounddevice 实现 + no-op)
- asr.py        豆包 ASR HTTP 客户端
"""

from ccp.services.voice.mode import is_voice_mode_enabled, set_voice_mode
from ccp.services.voice.asr import transcribe_audio, is_asr_configured
from ccp.services.voice.capture import capture_utterance

__all__ = [
    "is_voice_mode_enabled",
    "set_voice_mode",
    "transcribe_audio",
    "is_asr_configured",
    "capture_utterance",
]
