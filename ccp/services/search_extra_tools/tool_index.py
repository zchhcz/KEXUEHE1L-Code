"""工具搜索索引(TF-IDF)。对应原版 src/services/searchExtraTools/toolIndex.ts
+ src/services/skillSearch/localSearch.ts 的 tokenize/stem/tfidf/cosine。

deferred 工具(非 CORE_TOOLS 且非 always_load)不发完整 schema 给 API,
模型通过 SearchExtraTools 按关键词/TF-IDF 发现,再用 ExecuteExtraTool 调用。
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field

from ccp.Tool import Tool, Tools
from ccp.constants.tools import CORE_TOOLS

CJK_RANGE = re.compile(r"[一-鿿㐀-䶿]")

STOP_WORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "will", "would", "could",
    "should", "may", "might", "shall", "can", "need", "dare", "ought", "used",
    "to", "of", "in", "for", "on", "with", "at", "by", "from", "as", "into",
    "through", "during", "before", "after", "above", "below", "between", "out",
    "off", "over", "under", "again", "further", "then", "once", "here", "there",
    "when", "where", "why", "how", "all", "each", "every", "both", "few", "more",
    "most", "other", "some", "such", "no", "nor", "not", "only", "own", "same",
    "so", "than", "too", "very", "just", "because", "but", "and", "or", "if",
    "while", "this", "that", "these", "those", "it", "its", "i", "me", "my",
    "we", "our", "you", "your", "he", "him", "his", "she", "her", "they", "them",
    "their", "what", "which", "who", "whom", "use", "using",
})

TOOL_FIELD_WEIGHT = {"name": 3.0, "search_hint": 2.5, "description": 1.0}
DISPLAY_MIN_SCORE = float(os.environ.get("SEARCH_EXTRA_TOOLS_DISPLAY_MIN_SCORE", "0.10"))


def _is_cjk(ch: str) -> bool:
    return bool(ch) and bool(CJK_RANGE.match(ch))


def tokenize(text: str) -> list[str]:
    """分词:CJK 按双字 bigram,ASCII 按单词,去停用词。对应原版 tokenize。"""
    if not text:
        return []
    lower = text.lower()
    tokens: list[str] = []
    i = 0
    n = len(lower)
    while i < n:
        ch = lower[i]
        if _is_cjk(ch):
            run = ""
            while i < n and _is_cjk(lower[i]):
                run += lower[i]
                i += 1
            for j in range(len(run) - 1):
                tokens.append(run[j:j + 2])
        elif ch.isalnum():
            word = ""
            while i < n and (lower[i].isalnum() or lower[i] in "-_"):
                word += lower[i]
                i += 1
            cleaned = word.strip("-_")
            if cleaned and cleaned not in STOP_WORDS:
                tokens.append(cleaned)
        else:
            i += 1
    return tokens


def stem(word: str) -> str:
    """轻量词干还原。对应原版 stem。"""
    if not word or _is_cjk(word[0]):
        return word
    s = word
    if s.endswith("ing") and len(s) > 5:
        s = s[:-3]
    elif s.endswith("tion") and len(s) > 5:
        s = s[:-4]
    elif s.endswith("ness") and len(s) > 5:
        s = s[:-4]
    elif s.endswith("ment") and len(s) > 5:
        s = s[:-4]
    elif s.endswith("ers") and len(s) > 4:
        s = s[:-1]
    elif s.endswith("er") and len(s) > 4:
        s = s[:-2]
    elif s.endswith("es") and len(s) > 4:
        s = s[:-2]
    elif s.endswith("s") and len(s) > 3 and not s.endswith("ss"):
        s = s[:-1]
    elif s.endswith("ed") and len(s) > 4:
        s = s[:-2]
    elif s.endswith("ly") and len(s) > 4:
        s = s[:-2]
    return s


def tokenize_and_stem(text: str) -> list[str]:
    return [stem(t) for t in tokenize(text)]


def compute_weighted_tf(fields: list[tuple[list[str], float]]) -> dict[str, float]:
    """加权词频向量。对应原版 computeWeightedTf。"""
    weighted: dict[str, float] = {}
    for tokens, weight in fields:
        freq: dict[str, int] = {}
        for t in tokens:
            freq[t] = freq.get(t, 0) + 1
        max_f = max(freq.values()) if freq else 1
        for term, count in freq.items():
            val = (count / max_f) * weight
            if val > weighted.get(term, 0.0):
                weighted[term] = val
    return weighted


def compute_idf(index: list[list[str]]) -> dict[str, float]:
    """逆文档频率。对应原版 computeIdf。"""
    df: dict[str, int] = {}
    for tokens in index:
        for t in set(tokens):
            df[t] = df.get(t, 0) + 1
    n = len(index)
    if n == 0:
        return {}
    return {term: math.log(n / count) for term, count in df.items()}


def cosine_similarity(query_vec: dict[str, float], doc_vec: dict[str, float]) -> float:
    """余弦相似度。对应原版 cosineSimilarity。"""
    dot = 0.0
    norm_q = 0.0
    for term, qw in query_vec.items():
        dw = doc_vec.get(term, 0.0)
        dot += qw * dw
        norm_q += qw * qw
    norm_d = sum(dw * dw for dw in doc_vec.values())
    denom = math.sqrt(norm_q) * math.sqrt(norm_d)
    return 0.0 if denom == 0 else dot / denom


# ============================================================================
# isDeferredTool / 启用判定  (对应原版 utils/searchExtraTools.ts)
# ============================================================================
def is_deferred_tool(tool: Tool) -> bool:
    """非 CORE_TOOLS 且非 always_load 的工具需经 SearchExtraTools 发现。"""
    if getattr(tool, "always_load", False):
        return False
    if tool.name in CORE_TOOLS:
        return False
    return True


def is_search_extra_tools_enabled() -> bool:
    """是否启用 deferred 工具机制。对应原版 getSearchExtraToolsMode。
    默认开启(原版默认 tst:始终 defer 非 core 工具);KEXUEHE1L_ENABLE_SEARCH_EXTRA_TOOLS=0/off 关闭。
    """
    val = os.environ.get("KEXUEHE1L_ENABLE_SEARCH_EXTRA_TOOLS")
    if val is None:
        return True  # 默认开启,忠实于原版
    return val.lower() not in ("0", "false", "off", "no", "standard")


# ============================================================================
# 工具索引  (对应原版 buildToolIndex / searchTools / getToolIndex)
# ============================================================================
@dataclass
class ToolIndexEntry:
    name: str
    normalized_name: str
    description: str
    search_hint: str | None
    is_mcp: bool
    tokens: list[str] = field(default_factory=list)
    tf_vector: dict[str, float] = field(default_factory=dict)


@dataclass
class SearchExtraToolsResult:
    name: str
    description: str
    search_hint: str | None
    score: float
    is_mcp: bool


def parse_tool_name(name: str) -> tuple[list[str], str, bool]:
    """拆分工具名为可搜索单元。MCP(mcp__server__action)与 CamelCase 分别处理。"""
    if name.startswith("mcp__"):
        without = name[len("mcp__"):].lower()
        parts = [p for piece in without.split("__") for p in piece.split("_") if p]
        return parts, without.replace("__", " ").replace("_", " "), True
    parts = re.sub(r"([a-z])([A-Z])", r"\1 \2", name).replace("_", " ").lower().split()
    parts = [p for p in parts if p]
    return parts, " ".join(parts), False


async def _tool_description(tool: Tool) -> str:
    try:
        return await tool.prompt()
    except Exception:
        return ""


async def build_tool_index(tools: Tools) -> list[ToolIndexEntry]:
    """构建 deferred 工具的 TF-IDF 索引。对应原版 buildToolIndex。"""
    deferred = [t for t in tools if is_deferred_tool(t)]
    entries: list[ToolIndexEntry] = []
    for tool in deferred:
        name_parts, normalized_name, _is_mcp = parse_tool_name(tool.name)
        search_hint = getattr(tool, "search_hint", None) or ""
        description = await _tool_description(tool)

        name_tokens = tokenize_and_stem(" ".join(name_parts))
        hint_tokens = tokenize_and_stem(search_hint)
        desc_tokens = tokenize_and_stem(description)
        all_tokens = list({*name_tokens, *hint_tokens, *desc_tokens})

        tf_vector = compute_weighted_tf([
            (name_tokens, TOOL_FIELD_WEIGHT["name"]),
            (hint_tokens, TOOL_FIELD_WEIGHT["search_hint"]),
            (desc_tokens, TOOL_FIELD_WEIGHT["description"]),
        ])
        entries.append(ToolIndexEntry(
            name=tool.name, normalized_name=normalized_name,
            description=description, search_hint=search_hint or None,
            is_mcp=bool(getattr(tool, "is_mcp", False)),
            tokens=all_tokens, tf_vector=tf_vector,
        ))

    idf = compute_idf([e.tokens for e in entries])
    for entry in entries:
        entry.tf_vector = {t: tf * idf.get(t, 0.0) for t, tf in entry.tf_vector.items()}
    return entries


def search_tools(query: str, index: list[ToolIndexEntry], limit: int = 5) -> list[SearchExtraToolsResult]:
    """TF-IDF 余弦搜索。对应原版 searchTools。"""
    if not index or not query.strip():
        return []
    query_tokens = tokenize_and_stem(query)
    if not query_tokens:
        return []

    freq: dict[str, int] = {}
    for t in query_tokens:
        freq[t] = freq.get(t, 0) + 1
    max_f = max(freq.values()) if freq else 1
    query_tf = {t: c / max_f for t, c in freq.items()}
    idf = compute_idf([e.tokens for e in index])
    query_tfidf = {t: tf * idf.get(t, 0.0) for t, tf in query_tf.items()}

    query_lower = query.lower().replace("-", " ").replace("_", " ")
    results: list[SearchExtraToolsResult] = []
    for entry in index:
        score = cosine_similarity(query_tfidf, entry.tf_vector)
        if query_lower and entry.normalized_name and query_lower in entry.normalized_name:
            score = max(score, 0.75)
        if score >= DISPLAY_MIN_SCORE:
            results.append(SearchExtraToolsResult(
                name=entry.name, description=entry.description,
                search_hint=entry.search_hint, score=score, is_mcp=entry.is_mcp,
            ))
    results.sort(key=lambda r: r.score, reverse=True)
    return results[:limit]


# ============================================================================
# 关键词搜索  (对应原版 searchToolsWithKeywords)
# ============================================================================
async def search_tools_with_keywords(
    query: str, deferred_tools: list[Tool], all_tools: Tools, max_results: int,
) -> list[str]:
    """关键词匹配搜索(名称/描述/search_hint)。对应原版 searchToolsWithKeywords。"""
    query_lower = query.lower().strip()

    # 精确名匹配快速路径
    for t in deferred_tools:
        if t.name.lower() == query_lower:
            return [t.name]
    if not query_lower:
        return []

    # mcp__ 前缀
    if query_lower.startswith("mcp__") and len(query_lower) > 5:
        prefix = [t.name for t in deferred_tools if t.name.lower().startswith(query_lower)][:max_results]
        if prefix:
            return prefix

    terms = [t for t in query_lower.split() if t]
    required = [t[1:] for t in terms if t.startswith("+") and len(t) > 1]
    optional = [t for t in terms if not (t.startswith("+") and len(t) > 1)]
    scoring_terms = required + optional if required else terms
    patterns = {t: re.compile(rf"\b{re.escape(t)}\b") for t in scoring_terms}

    # 必含词预过滤
    candidates = deferred_tools
    if required:
        filtered = []
        for tool in deferred_tools:
            parts, _full, _mcp = parse_tool_name(tool.name)
            desc = (await _tool_description(tool)).lower()
            hint = (getattr(tool, "search_hint", None) or "").lower()
            if all((t in parts or any(t in p for p in parts) or patterns[t].search(desc) or (hint and patterns[t].search(hint))) for t in required):
                filtered.append(tool)
        candidates = filtered

    scored: list[tuple[str, int]] = []
    for tool in candidates:
        parts, full, is_mcp = parse_tool_name(tool.name)
        desc = (await _tool_description(tool)).lower()
        hint = (getattr(tool, "search_hint", None) or "").lower()
        score = 0
        for t in scoring_terms:
            pat = patterns[t]
            if t in parts:
                score += 12 if is_mcp else 10
            elif any(t in p for p in parts):
                score += 6 if is_mcp else 5
            if not score and full and t in full:
                score += 3
            if hint and pat.search(hint):
                score += 4
            if pat.search(desc):
                score += 2
        if score > 0:
            scored.append((tool.name, score))
    scored.sort(key=lambda x: x[1], reverse=True)
    return [name for name, _ in scored[:max_results]]


# ============================================================================
# 索引缓存  (对应原版 getToolIndex 的 memoize)
# ============================================================================
_cached_index: list[ToolIndexEntry] | None = None
_cached_key: str | None = None


async def get_tool_index(tools: Tools) -> list[ToolIndexEntry]:
    global _cached_index, _cached_key
    key = ",".join(sorted(t.name for t in tools))
    if _cached_index is not None and _cached_key == key:
        return _cached_index
    _cached_index = await build_tool_index(tools)
    _cached_key = key
    return _cached_index


def clear_tool_index_cache() -> None:
    global _cached_index, _cached_key
    _cached_index = None
    _cached_key = None
