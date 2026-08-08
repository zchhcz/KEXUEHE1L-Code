"""三层压缩子系统。对应原版 src/services/compact/。

- micro_compact:清旧 tool_result 内容(白名单 Read/Bash/Grep/Glob),保留结构
- session_memory + session_memory_compact:后台 markdown 笔记做摘要(不调模型)
- compact:传统 API 摘要(/compact + 兜底),PTL 重试,build_post_compact_messages
- reactive_compact:prompt-too-long 单次压缩重试
- auto_compact:token 阈值自动压缩跟踪 + 熔断
- post_compact_reinject:50K 预算重新注入文件/技能
- post_compact_cleanup:压缩后重置缓存
"""

from __future__ import annotations

from ccp.services.compact.auto_compact import (
    AutoCompactTrackingState,
    TokenWarningState,
    auto_compact_if_needed,
    calculate_token_warning_state,
    estimate_max_turn_growth,
    get_auto_compact_threshold,
    get_effective_context_window,
    is_auto_compact_enabled,
    should_auto_compact,
)
from ccp.services.compact.compact import (
    CompactionResult,
    build_post_compact_messages,
    compact_conversation,
    create_compact_boundary_message,
)
from ccp.services.compact.micro_compact import (
    MICROCOMPACTABLE_TOOLS,
    MicrocompactResult,
    microcompact_messages,
)
from ccp.services.compact.reactive_compact import (
    is_withheld_prompt_too_long,
    try_reactive_compact,
)
from ccp.services.compact.token_estimation import estimate_message_tokens

__all__ = [
    "AutoCompactTrackingState",
    "TokenWarningState",
    "CompactionResult",
    "MicrocompactResult",
    "MICROCOMPACTABLE_TOOLS",
    "auto_compact_if_needed",
    "calculate_token_warning_state",
    "estimate_max_turn_growth",
    "get_auto_compact_threshold",
    "get_effective_context_window",
    "is_auto_compact_enabled",
    "should_auto_compact",
    "build_post_compact_messages",
    "compact_conversation",
    "create_compact_boundary_message",
    "microcompact_messages",
    "is_withheld_prompt_too_long",
    "try_reactive_compact",
    "estimate_message_tokens",
]
