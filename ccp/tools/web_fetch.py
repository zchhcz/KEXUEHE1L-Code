"""WebFetch 工具。对应原版 packages/builtin-tools/src/tools/WebFetchTool/。

取 URL 内容,转 markdown,用小模型按 prompt 提取信息后返回。
- HTTP->HTTPS 升级;同源重定向才自动跟随,跨源返回重定向提示
- 15 分钟 LRU 缓存(对应原版 URL_CACHE)
- 二进制内容存盘后附带路径提示
- 超限结果走 apply_result_budget 持久化
"""

from __future__ import annotations

import asyncio
import os
import time
import urllib.parse
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import WEB_FETCH_TOOL_NAME
from ccp.tools.common import apply_result_budget, truncate_output

MAX_RESULT_SIZE_WEB = 100_000
MAX_MARKDOWN_LENGTH = 100_000
MAX_HTTP_CONTENT_LENGTH = 10 * 1024 * 1024  # 10MB
DEFAULT_FETCH_TIMEOUT_MS = 60_000
MAX_REDIRECTS = 10
CACHE_TTL_SECONDS = 15 * 60  # 15 分钟


class WebFetchInput(BaseModel):
    url: str = Field(..., description="The URL to fetch content from")
    prompt: str = Field(..., description="The prompt to run on the fetched content")


# 15 分钟 TTL 缓存:url -> (content, code, codeText, contentType, bytes, ts)
_URL_CACHE: dict[str, dict] = {}


def _clear_cache() -> None:
    _URL_CACHE.clear()


def _cache_get(url: str) -> dict | None:
    entry = _URL_CACHE.get(url)
    if entry is None:
        return None
    if time.monotonic() - entry["ts"] > CACHE_TTL_SECONDS:
        _URL_CACHE.pop(url, None)
        return None
    return entry


def _cache_set(url: str, entry: dict) -> None:
    entry["ts"] = time.monotonic()
    _URL_CACHE[url] = entry


_WEB_FETCH_PROMPT = (
    "IMPORTANT: WebFetch WILL FAIL for authenticated or private URLs. Before using this tool, "
    "check if the URL points to an authenticated service (e.g. Google Docs, Confluence, Jira, GitHub). "
    "If so, look for a specialized MCP tool that provides authenticated access.\n"
    "- Fetches content from a specified URL and processes it using an AI model\n"
    "- Takes a URL and a prompt as input\n"
    "- Fetches the URL content, converts HTML to markdown\n"
    "- Processes the content with the prompt using a small, fast model\n"
    "- Returns the model's response about the content\n"
    "- Use this tool when you need to retrieve and analyze web content\n\n"
    "Usage notes:\n"
    "  - IMPORTANT: If an MCP-provided web fetch tool is available, prefer using that tool instead "
    "of this one, as it may have fewer restrictions.\n"
    "  - The URL must be a fully-formed valid URL\n"
    "  - HTTP URLs will be automatically upgraded to HTTPS\n"
    "  - The prompt should describe what information you want to extract from the page\n"
    "  - This tool is read-only and does not modify any files\n"
    "  - Results may be summarized if the content is very large\n"
    "  - Includes a self-cleaning 15-minute cache for faster responses when repeatedly "
    "accessing the same URL\n"
    "  - When a URL redirects to a different host, the tool will inform you and provide the "
    "redirect URL in a special format. You should then make a new WebFetch request with the "
    "redirect URL to fetch the content.\n"
    "  - For GitHub URLs, prefer using the gh CLI via Bash instead (e.g. gh pr view, gh issue view, gh api).\n"
)


class WebFetchTool(Tool):
    name = WEB_FETCH_TOOL_NAME
    search_hint = "fetch and extract content from a URL"
    max_result_size_chars = MAX_RESULT_SIZE_WEB
    should_defer = True
    input_schema = WebFetchInput

    async def description(self, input_: dict, options: dict) -> str:
        url = (input_ or {}).get("url", "")
        try:
            host = urllib.parse.urlparse(url).hostname or ""
            if host:
                return f"Claude wants to fetch content from {host}"
        except Exception:
            pass
        return "Claude wants to fetch content from this URL"

    async def prompt(self) -> str:
        return _WEB_FETCH_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        url = (input_ or {}).get("url", "")
        try:
            parsed = urllib.parse.urlparse(url)
        except Exception:
            return ValidationResult.fail(f'Error: Invalid URL "{url}". The URL provided could not be parsed.')
        if not parsed.scheme or not parsed.hostname:
            return ValidationResult.fail(f'Error: Invalid URL "{url}". The URL provided could not be parsed.')
        if parsed.username or parsed.password:
            return ValidationResult.fail(f'Error: Invalid URL "{url}". URLs with credentials are not allowed.')
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        url = args["url"]
        prompt = args.get("prompt", "")
        start = time.monotonic()

        cached = _cache_get(url)
        if cached is not None:
            content = cached["content"]
            code = cached["code"]
            code_text = cached["codeText"]
            content_type = cached["contentType"]
            n_bytes = cached["bytes"]
        else:
            fetched = await _fetch_markdown(url, context)
            if fetched.get("type") == "redirect":
                msg = _redirect_message(url, fetched["redirectUrl"], fetched["statusCode"])
                return ToolResult(data=msg)
            content = fetched["content"]
            code = fetched["code"]
            code_text = fetched["codeText"]
            content_type = fetched["contentType"]
            n_bytes = fetched["bytes"]
            _cache_set(url, {
                "content": content, "code": code, "codeText": code_text,
                "contentType": content_type, "bytes": n_bytes,
            })

        # 用小模型按 prompt 提取
        result_text = content
        if prompt and prompt.strip():
            try:
                result_text = await _apply_prompt_to_markdown(prompt, content, context)
            except Exception as e:  # noqa: BLE001
                # 小模型失败时退回原始 markdown
                result_text = f"{content}\n\n[secondary model failed: {e}]"

        if len(result_text) > MAX_MARKDOWN_LENGTH:
            result_text = truncate_output(result_text, MAX_MARKDOWN_LENGTH)

        duration_ms = int((time.monotonic() - start) * 1000)
        output = (
            f"url: {url}\n"
            f"code: {code} {code_text}\n"
            f"bytes: {n_bytes}\n"
            f"durationMs: {duration_ms}\n\n"
            f"{result_text}"
        )
        content_out, _ = apply_result_budget(output, self.max_result_size_chars, tool_name=self.name)
        return ToolResult(data=content_out)


# ============================================================================
# HTTP 抓取 + HTML->markdown
# ============================================================================
async def _fetch_markdown(url: str, context: ToolUseContext) -> dict:
    """抓取 URL,HTML 转 markdown。对应原版 getURLMarkdownContent + getWithPermittedRedirects。"""
    upgraded = _upgrade_https(url)
    return await _get_with_permitted_redirects(upgraded, context, _is_permitted_redirect, depth=0)


def _upgrade_https(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "http":
        parsed = parsed._replace(scheme="https")
    return urllib.parse.urlunparse(parsed)


def _is_permitted_redirect(original_url: str, redirect_url: str) -> bool:
    """仅同源(含去 www)重定向才自动跟随。对应原版 isPermittedRedirect。"""
    try:
        a = urllib.parse.urlparse(original_url)
        b = urllib.parse.urlparse(redirect_url)
        if a.scheme != b.scheme or a.port != b.port:
            return False
        if b.username or b.password:
            return False
        strip = lambda h: h[4:] if h.startswith("www.") else h  # noqa: E731
        return strip(a.hostname or "") == strip(b.hostname or "")
    except Exception:
        return False


async def _get_with_permitted_redirects(url: str, context: ToolUseContext, checker, depth: int) -> dict:
    if depth > MAX_REDIRECTS:
        return {"type": "error", "message": f"Too many redirects (exceeded {MAX_REDIRECTS})"}

    headers = {
        "Accept": "text/markdown, text/html, */*",
        "User-Agent": "kexuehe1l-code-python/2.8.3",
    }
    timeout = DEFAULT_FETCH_TIMEOUT_MS / 1000
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            resp = await client.get(url, headers=headers)
    except Exception as e:  # noqa: BLE001
        return {"type": "error", "message": f"Request failed: {e}"}

    # 重定向处理
    if resp.status_code in (301, 302, 307, 308):
        location = resp.headers.get("location")
        if not location:
            return {"type": "error", "message": "Redirect missing Location header"}
        redirect_url = urllib.parse.urljoin(url, location)
        if checker(url, redirect_url):
            return await _get_with_permitted_redirects(redirect_url, context, checker, depth + 1)
        return {
            "type": "redirect",
            "originalUrl": url,
            "redirectUrl": redirect_url,
            "statusCode": resp.status_code,
        }

    if resp.status_code != 200:
        return {
            "type": "ok", "content": f"HTTP {resp.status_code} {resp.reason_phrase}",
            "code": resp.status_code, "codeText": resp.reason_phrase,
            "contentType": "", "bytes": 0,
        }

    content_type = resp.headers.get("content-type", "")
    raw = resp.content
    if len(raw) > MAX_HTTP_CONTENT_LENGTH:
        raw = raw[:MAX_HTTP_CONTENT_LENGTH]
    text = raw.decode("utf-8", errors="replace")

    if "text/html" in content_type:
        markdown = _html_to_markdown(text)
    else:
        markdown = text

    return {
        "type": "ok",
        "content": markdown,
        "code": resp.status_code,
        "codeText": resp.reason_phrase or "OK",
        "contentType": content_type,
        "bytes": len(raw),
    }


def _redirect_message(original_url: str, redirect_url: str, status_code: int) -> str:
    status_text = {301: "Moved Permanently", 308: "Permanent Redirect",
                   307: "Temporary Redirect"}.get(status_code, "Found")
    return (
        "REDIRECT DETECTED: The URL redirects to a different host.\n\n"
        f"Original URL: {original_url}\n"
        f"Redirect URL: {redirect_url}\n"
        f"Status: {status_code} {status_text}\n\n"
        "To complete your request, I need to fetch content from the redirected URL. "
        f'Please use WebFetch again with the redirect URL: "{redirect_url}"'
    )


# ============================================================================
# HTML -> markdown (轻量实现,纯 Python;原版用 turndown)
# ============================================================================
def _html_to_markdown(html: str) -> str:
    """轻量 HTML 转 markdown。原版用 turndown;此处用正则 + 标签替换近似。"""
    import re

    if not html:
        return ""
    # 移除 script/style/noscript
    html = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
    # 标题 -> markdown #(先于块标签剥离,保留 <hN> 标签)
    for i in range(6, 0, -1):
        html = re.sub(rf"<h{i}[^>]*>(.*?)</h{i}>", lambda m, n=i: "\n" + "#" * n + " " + m.group(1).strip() + "\n",
                      html, flags=re.DOTALL | re.IGNORECASE)
    # 块级标签前加换行(不含 h[1-6],已处理)
    html = re.sub(r"<(p|div|br|li|tr|section|article|header|footer)[^>]*>", "\n", html, flags=re.IGNORECASE)
    html = re.sub(r"</(p|div|li|tr|section|article|header|footer)>", "\n", html, flags=re.IGNORECASE)
    # 链接 [text](href)(支持单/双引号)
    html = re.sub(r'<a\s[^>]*href=["\']([^"\']*)["\'][^>]*>(.*?)</a>', r"[\2](\1)", html, flags=re.DOTALL | re.IGNORECASE)
    # 加粗/斜体
    html = re.sub(r"<(b|strong)[^>]*>(.*?)</\1>", r"**\2**", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<(i|em)[^>]*>(.*?)</\1>", r"*\2*", html, flags=re.DOTALL | re.IGNORECASE)
    # 列表项
    html = re.sub(r"<li[^>]*>", "- ", html, flags=re.IGNORECASE)
    # 代码块
    html = re.sub(r"<pre[^>]*>(.*?)</pre>", lambda m: "\n```\n" + _strip_tags(m.group(1)) + "\n```\n",
                  html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<code[^>]*>(.*?)</code>", r"`\1`", html, flags=re.DOTALL | re.IGNORECASE)
    # 剩余标签剥离
    text = _strip_tags(html)
    # 折叠多余空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _strip_tags(html: str) -> str:
    import re

    text = re.sub(r"<[^>]+>", "", html)
    # HTML 实体
    entities = {"&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'", "&nbsp;": " "}
    for k, v in entities.items():
        text = text.replace(k, v)
    return text


# ============================================================================
# 小模型 prompt 提取  (对应原版 applyPromptToMarkdown + queryHaiku)
# ============================================================================
async def _apply_prompt_to_markdown(prompt: str, markdown: str, context: ToolUseContext) -> str:
    """用小模型把 prompt 应用到 markdown 内容。对应原版 applyPromptToMarkdown。"""
    truncated = markdown
    if len(markdown) > MAX_MARKDOWN_LENGTH:
        truncated = markdown[:MAX_MARKDOWN_LENGTH] + "\n\n[Content truncated due to length...]"

    model_prompt = (
        f"Web page content:\n---\n{truncated}\n---\n\n{prompt}\n\n"
        "Provide a concise response based only on the content above. In your response:\n"
        " - Enforce a strict 125-character maximum for quotes from any source document.\n"
        " - Use quotation marks for exact language from articles; any language outside of "
        "the quotation should never be word-for-word the same.\n"
        " - You are not a lawyer and never comment on the legality of your own prompts and responses.\n"
    )

    from ccp.api.client import build_request_headers, messages_url
    from ccp.api.errors import APIError
    from ccp.utils.model import HAIKU_45, get_main_loop_model

    config = _client_config(context)
    model = os.environ.get("KEXUEHE1L_SMALL_MODEL") or HAIKU_45
    # 主模型本身若是兼容第三方(如本机 GLM),则小模型也用主模型,避免 haiku 不可达
    main = get_main_loop_model()
    provider = os.environ.get("KEXUEHE1L_USE_OPENAI") or os.environ.get("KEXUEHE1L_BASE_URL")
    if provider and "anthropic.com" not in (config.base_url or ""):
        model = main

    params = {
        "model": model,
        "max_tokens": 4096,
        "messages": [{"role": "user", "content": model_prompt}],
    }
    headers = build_request_headers(config)
    url = messages_url(config)
    timeout = 120.0
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, json=params, headers=headers)
    if resp.status_code != 200:
        raise APIError(status=resp.status_code, message=f"secondary model HTTP {resp.status_code}", error_type="api_error")
    data = resp.json()
    content = data.get("content", [])
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            return block.get("text", "")
    return "No response from model"


def _client_config(context: ToolUseContext):
    """从上下文取 client config,否则现建一个。"""
    cfg = getattr(context, "client_config", None)
    if cfg is not None:
        return cfg
    from ccp.api.client import get_anthropic_client

    return get_anthropic_client()
