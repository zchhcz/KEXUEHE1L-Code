"""Computer Use 子系统。对应原版 packages/@ant/computer-use-*。

屏幕截图 / 键鼠控制。原版为原生 napi 包;端口用纯库 stub(pyperclip/pyautogui 可选),
默认 is_enabled=False。env CCP_ENABLE_COMPUTER_USE=1 + 安装 pyautogui 后可用。
"""

from __future__ import annotations

import os


def is_computer_use_enabled() -> bool:
    return os.environ.get("CCP_ENABLE_COMPUTER_USE", "").lower() in ("1", "true", "yes", "on")


def screenshot() -> bytes | None:
    """截屏,返回 PNG 字节。对应原版 computer-use screenshot。
    需 pyautogui/mss;不可用返回 None。"""
    if not is_computer_use_enabled():
        return None
    try:
        import mss  # type: ignore

        with mss.MSS() as sct:
            mon = sct.monitors[1]
            img = sct.grab(mon)
            return mss.tools.to_png(img.rgb, img.size)  # type: ignore[attr-defined]
    except Exception:
        return None


def mouse_move(x: int, y: int) -> bool:
    if not is_computer_use_enabled():
        return False
    try:
        import pyautogui  # type: ignore

        pyautogui.moveTo(x, y)
        return True
    except Exception:
        return False


def key_press(keys: str) -> bool:
    if not is_computer_use_enabled():
        return False
    try:
        import pyautogui  # type: ignore

        pyautogui.press(keys)
        return True
    except Exception:
        return False


__all__ = ["is_computer_use_enabled", "screenshot", "mouse_move", "key_press"]
