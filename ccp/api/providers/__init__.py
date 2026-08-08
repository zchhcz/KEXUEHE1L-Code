"""Provider 适配层。对应原版 src/services/api/{openai,grok,gemini}/ + bedrockClient + model-provider 包。

7 个 provider,统一入口仍是 ``ccp.api.claude.query_model_with_streaming``:
按 ``get_api_provider()`` 分发,所有 provider 都 **yield Anthropic SSE 事件**,
``query.py._stream_turn`` 零改动。

- firstParty/bedrock/vertex/foundry:Anthropic-native(同请求/响应格式,换端点+鉴权)
- openai/grok:OpenAI 兼容(共享转换:messages/tools/stream_adapter/usage)
- gemini:Gemini-native(独立转换)
"""

from __future__ import annotations

# provider 名常量(对应原版 src/utils/model/providers.ts 的 ApiProvider 联合类型)
FIRST_PARTY = "firstParty"
BEDROCK = "bedrock"
VERTEX = "vertex"
FOUNDRY = "foundry"
OPENAI = "openai"
GEMINI = "gemini"
GROK = "grok"

__all__ = [
    "FIRST_PARTY",
    "BEDROCK",
    "VERTEX",
    "FOUNDRY",
    "OPENAI",
    "GEMINI",
    "GROK",
]
