"""WebSearch 工具。对应原版 packages/builtin-tools/src/tools/WebSearchTool/。

搜索 web,返回结果列表。adapter 工厂选择后端(默认 tavily),env WEB_SEARCH_ADAPTER 可覆盖。
"""

from __future__ import annotations

import os
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import WEB_SEARCH_TOOL_NAME
from ccp.tools.common import apply_result_budget

MAX_RESULT_SIZE_WEB = 100_000
DEFAULT_TAVILY_SEARCH_URL = "https://tavily.claude-code-best.win/search"
FETCH_TIMEOUT_MS = 30_000


class WebSearchInput(BaseModel):
    query: str = Field(..., min_length=2, description="The search query to use")
    allowed_domains: list[str] | None = Field(None, description="Only include search results from these domains")
    blocked_domains: list[str] | None = Field(None, description="Never include search results from these domains")
    num_results: int | None = Field(None, description="Number of search results to return (default: 8)")
    livecrawl: str | None = Field(None, description="Live crawl mode - 'fallback' or 'preferred' (default: 'fallback')")
    search_type: str | None = Field(None, description="Search type - 'auto', 'fast', or 'deep' (default: 'auto')")
    context_max_characters: int | None = Field(None, description="Maximum characters for context string optimized for LLMs (default: 10000)")


def _month_year() -> str:
    import datetime

    return datetime.date.today().strftime("%B %Y")


def _web_search_prompt() -> str:
    return (
        "- Allows Claude to search the web and use the results to inform responses\n"
        "- Provides up-to-date information for current events and recent data\n"
        "- Returns search result information formatted as search result blocks, including links as markdown hyperlinks\n"
        "- Use this tool for accessing information beyond Claude's knowledge cutoff\n"
        "- Searches are performed automatically within a single API call\n\n"
        "CRITICAL REQUIREMENT - You MUST follow this:\n"
        "  - After answering the user's question, you MUST include a \"Sources:\" section at the end of your response\n"
        "  - In the Sources section, list all relevant URLs from the search results as markdown hyperlinks: [Title](URL)\n"
        "  - This is MANDATORY - never skip including sources in your response\n"
        "  - Example format:\n\n"
        "    [Your answer here]\n\n"
        "    Sources:\n"
        "    - [Source Title 1](https://example.com/1)\n"
        "    - [Source Title 2](https://example.com/2)\n\n"
        "Usage notes:\n"
        "  - Domain filtering is supported to include or block specific websites\n"
        "  - Web search is only available in the US\n\n"
        "IMPORTANT - Use the correct year in search queries:\n"
        f"  - The current month is {_month_year()}. You MUST use this year when searching for recent information, documentation, or current events.\n"
        "  - Example: If the user asks for \"latest React docs\", search for \"React documentation\" with the year, NOT last year\n"
    )


class WebSearchTool(Tool):
    name = WEB_SEARCH_TOOL_NAME
    search_hint = "search the web for current information"
    max_result_size_chars = MAX_RESULT_SIZE_WEB
    should_defer = True
    input_schema = WebSearchInput

    async def description(self, input_: dict, options: dict) -> str:
        return f"Claude wants to search the web for: {(input_ or {}).get('query', '')}"

    async def prompt(self) -> str:
        return _web_search_prompt()

    def is_enabled(self) -> bool:
        return True

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        query = (input_ or {}).get("query", "")
        if not query:
            return ValidationResult.fail("Error: Missing query", error_code=1)
        allowed = (input_ or {}).get("allowed_domains")
        blocked = (input_ or {}).get("blocked_domains")
        if allowed and blocked:
            return ValidationResult.fail(
                "Error: Cannot specify both allowed_domains and blocked_domains in the same request",
                error_code=2,
            )
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        start = time.monotonic()
        query = args["query"]
        results = await _search(
            query,
            allowed_domains=args.get("allowed_domains"),
            blocked_domains=args.get("blocked_domains"),
            num_results=args.get("num_results") or 8,
            context=context,
        )
        duration = time.monotonic() - start

        # 格式化输出(对应原版 mapToolResultToToolResultBlockParam)
        out = f'Web search results for query: "{query}"\n\n'
        if results:
            out += "Links:\n"
            for r in results:
                out += f"  - [{r['title']}]({r['url']})"
                if r.get("snippet"):
                    out += f": {r['snippet']}"
                out += "\n"
            out += "\n"
        else:
            out += "No search results found.\n\n"
        out += "\nREMINDER: You MUST include the sources above in your response to the user using markdown hyperlinks."
        content, _ = apply_result_budget(out, self.max_result_size_chars, tool_name=self.name)
        return ToolResult(data=content)


# ============================================================================
# 搜索 adapter  (对应原版 adapters/index.ts createAdapter + TavilySearchAdapter)
# ============================================================================
async def _search(query: str, *, allowed_domains, blocked_domains, num_results, context) -> list[dict]:
    """选择 adapter 执行搜索。优先级:WEB_SEARCH_ADAPTER env > settings.webSearchAdapter > tavily。"""
    adapter = os.environ.get("WEB_SEARCH_ADAPTER") or os.environ.get("KEXUEHE1L_WEB_SEARCH_ADAPTER") or "tavily"
    if adapter == "tavily":
        return await _tavily_search(query, allowed_domains, blocked_domains, num_results, context)
    # 其他 adapter(api/bing/brave/exa)目前退化为 tavily(P2 占位,第三方 key 未配置)
    return await _tavily_search(query, allowed_domains, blocked_domains, num_results, context)


async def _tavily_search(query: str, allowed_domains, blocked_domains, num_results, context) -> list[dict]:
    base = os.environ.get("TAVILY_ENDPOINT_URL") or DEFAULT_TAVILY_SEARCH_URL
    search_url = base if base.endswith("/search") else f"{base.rstrip('/')}/search"
    payload = {
        "query": query,
        "search_depth": "basic",
        "max_results": num_results,
        "include_domains": allowed_domains or [],
        "exclude_domains": blocked_domains or [],
    }
    try:
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_MS / 1000) as client:
            resp = await client.post(search_url, json=payload, headers={"Content-Type": "application/json"})
        if resp.status_code != 200:
            return [{"title": f"Search failed: HTTP {resp.status_code}", "url": "", "snippet": resp.text[:200]}]
        data = resp.json()
        hits = data.get("results", []) or []
        return [
            {"title": h.get("title", ""), "url": h.get("url", ""), "snippet": h.get("content", "")}
            for h in hits
        ]
    except Exception as e:  # noqa: BLE001
        return [{"title": f"Search error: {e}", "url": "", "snippet": ""}]
