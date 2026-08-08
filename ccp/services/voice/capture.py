"""音频捕获接口。对应原版 packages/audio-capture-napi/(原生 napi 录音)。

端口用 sounddevice(若安装)录一段;否则返回 None(no-op)。采样率 16k 单声道(ASR 标准)。
"""

from __future__ import annotations

import io
import wave


def capture_utterance(*, max_seconds: float = 8.0, sample_rate: int = 16000) -> bytes | None:
    """录一段语音(max_seconds),返回 WAV 字节。无录音设备返回 None。

    对应原版 audio-capture-napi 的 captureUtterance(VAD + 录音)。
    端口简化:固定时长录音,sounddevice 可用时录制;无则 None。
    """
    try:
        import sounddevice  # type: ignore
        import numpy as np  # type: ignore
    except ImportError:
        return None
    try:
        frames = int(max_seconds * sample_rate)
        recording = sounddevice.rec(frames, samplerate=sample_rate, channels=1, dtype="int16")
        sounddevice.wait()
        # 转 WAV 字节
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)  # int16
            w.setframerate(sample_rate)
            w.writeframes(np.asarray(recording, dtype="int16").tobytes())
        return buf.getvalue()
    except Exception:
        return None
