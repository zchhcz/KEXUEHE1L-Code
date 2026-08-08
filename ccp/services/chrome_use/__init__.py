"""Chrome Use 子系统。对应原版 packages/@ant/claude-for-chrome-mcp/。

浏览器自动化:navigate / read_page / find / form_input / computer / javascript_exec。
原版为 Chrome 扩展 + socket pool(tab group 多 tab);端口用 playwright 简化为单 page
(模块单例 browser/page,headless 可配)。env CCP_ENABLE_CHROME_USE=1 开启。

装库:`pip install playwright` + `playwright install chromium`。
未装 playwright / 未启用 env -> 各函数返回 {"error": ...}(不抛,对齐 scaffold 风格)。
"""

from __future__ import annotations

import os
from typing import Any

# 模块单例(playwright browser/page,惰性创建,跨调用复用)
_PLAYWRIGHT_CTX: Any = None  # async_playwright() context manager
_BROWSER: Any = None
_PAGE: Any = None

# read_page 输出上限(对齐原版 read_page max_chars 默认 50000)
DEFAULT_MAX_CHARS = 50_000


def is_chrome_use_enabled() -> bool:
    return os.environ.get("CCP_ENABLE_CHROME_USE", "").lower() in ("1", "true", "yes", "on")


async def _ensure_page() -> Any:
    """惰性启动 playwright + chromium,返回单例 page。失败抛 ImportError/RuntimeError。

    headless 由 env CCP_CHROME_HEADLESS 控制(默认 headless=1;设 0 开有头)。"""
    global _PLAYWRIGHT_CTX, _BROWSER, _PAGE
    if _PAGE is not None:
        return _PAGE
    try:
        from playwright.async_api import async_playwright  # type: ignore
    except ImportError as e:
        raise ImportError("playwright not installed") from e
    headless = os.environ.get("CCP_CHROME_HEADLESS", "1").lower() not in ("0", "false", "no", "off")
    _PLAYWRIGHT_CTX = async_playwright()
    await _PLAYWRIGHT_CTX.start()
    _BROWSER = await _PLAYWRIGHT_CTX.chromium.launch(headless=headless)
    _PAGE = await _BROWSER.new_page()
    return _PAGE


async def _err(result: dict) -> dict:
    return result


async def navigate(url: str) -> dict:
    """打开 URL。对应原版 navigate。返回 {url, title, status}。"""
    if not is_chrome_use_enabled():
        return {"error": "chrome use disabled (set CCP_ENABLE_CHROME_USE=1)"}
    try:
        page = await _ensure_page()
        # 无协议补 https://
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        await page.wait_for_load_state("networkidle", timeout=10_000)
        title = await page.title()
        return {
            "url": page.url,
            "title": title,
            "status": resp.status if resp else None,
        }
    except Exception as e:
        return {"error": str(e)}


async def read_page(*, filter: str = "all", max_chars: int = DEFAULT_MAX_CHARS) -> dict:
    """读页面文本。对应原版 read_page(原版返 accessibility tree;端口简化返 body innerText)。

    filter='interactive' 仅返 button/a/input 文本;'all' 返全文。截断到 max_chars。"""
    if not is_chrome_use_enabled():
        return {"error": "chrome use disabled"}
    try:
        page = await _ensure_page()
        if filter == "interactive":
            # 取交互元素文本(button/a/input/textarea/select)
            els = await page.query_selector_all("button, a, input, textarea, select, [role=button], [role=link]")
            texts: list[str] = []
            for el in els:
                t = await el.inner_text()
                if t and t.strip():
                    texts.append(t.strip())
                else:
                    # input 用 value/placeholder
                    v = await el.get_attribute("value") or await el.get_attribute("placeholder")
                    if v:
                        texts.append(v)
            text = "\n".join(texts)
        else:
            text = await page.inner_text("body")
        if len(text) > max_chars:
            text = text[:max_chars] + "\n...(truncated)"
        return {"text": text, "truncated": len(text) >= max_chars, "url": page.url}
    except Exception as e:
        return {"error": str(e)}


async def find(query: str, *, max_results: int = 20) -> dict:
    """用自然语言/文本找元素。对应原版 find(原版用 AI 匹配;端口用 text=locator)。

    返回 {count, first_text, ref}(ref 简化为索引 ref_0..ref_N)。"""
    if not is_chrome_use_enabled():
        return {"error": "chrome use disabled"}
    try:
        page = await _ensure_page()
        loc = page.get_by_text(query, exact=False)
        count = await loc.count()
        if count == 0:
            # fallback: 用 contains
            loc = page.locator(f"text={query}")
            count = await loc.count()
        results = []
        for i in range(min(count, max_results)):
            try:
                t = await loc.nth(i).inner_text()
                results.append({"ref": f"ref_{i}", "text": (t or "")[:200]})
            except Exception:
                results.append({"ref": f"ref_{i}", "text": ""})
        return {"count": count, "results": results[:max_results], "url": page.url}
    except Exception as e:
        return {"error": str(e)}


async def fill_form(ref: str, value: Any) -> dict:
    """填表单。对应原版 form_input(原版用 element ref ID;端口 ref 简化为 CSS selector
    或 placeholder 文本)。"""
    if not is_chrome_use_enabled():
        return {"error": "chrome use disabled"}
    try:
        page = await _ensure_page()
        # ref 优先当 CSS selector,失败当 placeholder
        target = ref
        try:
            await page.fill(target, str(value))
        except Exception:
            # fallback: 按 placeholder 匹配
            loc = page.get_by_placeholder(ref, exact=False)
            await loc.fill(str(value))
        return {"ref": ref, "value": str(value), "status": "filled", "url": page.url}
    except Exception as e:
        return {"error": str(e)}


async def computer(action: str, *, coordinate=None, text: str | None = None,
                   duration: float | None = None, scroll_direction: str | None = None,
                   scroll_amount: int = 3, key: str | None = None) -> dict:
    """鼠标/键盘操作。对应原版 computer(action, ...)。

    支持:left_click/right_click/double_click/type/screenshot/scroll/key/wait/hover。"""
    if not is_chrome_use_enabled():
        return {"error": "chrome use disabled"}
    try:
        page = await _ensure_page()
        if action == "screenshot":
            png = await page.screenshot()
            return {"status": "screenshot", "bytes": len(png), "url": page.url}
        if action == "wait":
            await page.wait_for_timeout(int((duration or 1) * 1000))
            return {"status": "waited", "seconds": duration or 1}
        if action == "type" and text is not None:
            await page.keyboard.type(text)
            return {"status": "typed", "text": text}
        if action == "key" and (key or text):
            await page.keyboard.press(key or text)
            return {"status": "key", "key": key or text}
        if action in ("left_click", "right_click", "double_click") and coordinate:
            x, y = coordinate[0], coordinate[1]
            if action == "right_click":
                await page.mouse.click(x, y, button="right")
            elif action == "double_click":
                await page.mouse.dblclick(x, y)
            else:
                await page.mouse.click(x, y)
            return {"status": action, "coordinate": [x, y]}
        if action == "hover" and coordinate:
            await page.mouse.move(coordinate[0], coordinate[1])
            return {"status": "hover", "coordinate": coordinate}
        if action == "scroll" and coordinate and scroll_direction:
            dy = scroll_amount * 100 * (1 if scroll_direction == "down" else -1 if scroll_direction == "up" else 0)
            dx = scroll_amount * 100 * (1 if scroll_direction == "right" else -1 if scroll_direction == "left" else 0)
            await page.mouse.wheel(dx, dy)
            return {"status": "scroll", "direction": scroll_direction, "amount": scroll_amount}
        return {"error": f"unsupported action or missing args: {action}"}
    except Exception as e:
        return {"error": str(e)}


async def javascript_exec(text: str) -> dict:
    """在页面上下文执行 JS。对应原版 javascript_tool(javascript_exec)。

    返回 {result}(最后表达式值)。不接 return 语句(对齐原版)。"""
    if not is_chrome_use_enabled():
        return {"error": "chrome use disabled"}
    try:
        page = await _ensure_page()
        result = await page.evaluate(text)
        return {"result": result, "url": page.url}
    except Exception as e:
        return {"error": str(e)}


async def close_chrome() -> dict:
    """关闭浏览器(对应原版 disconnect)。best-effort。"""
    global _PLAYWRIGHT_CTX, _BROWSER, _PAGE
    try:
        if _BROWSER is not None:
            await _BROWSER.close()
    except Exception:
        pass
    try:
        if _PLAYWRIGHT_CTX is not None:
            await _PLAYWRIGHT_CTX.stop()
    except Exception:
        pass
    _PLAYWRIGHT_CTX = None
    _BROWSER = None
    _PAGE = None
    return {"status": "closed"}


__all__ = [
    "is_chrome_use_enabled",
    "navigate",
    "read_page",
    "find",
    "fill_form",
    "computer",
    "javascript_exec",
    "close_chrome",
]
