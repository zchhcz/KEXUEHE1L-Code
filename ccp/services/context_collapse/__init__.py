"""Context Collapse 子系统。对应原版 src/services/contextCollapse/。

原版在本逆向版是 stub;此处按其接口 + query.ts 集成点实现 commit-log 投影模型:
- CollapseStore(staged + committed + project_view)
- apply_collapses_if_needed / recover_from_overflow / is_withheld_prompt_too_long
"""

from __future__ import annotations

from ccp.services.context_collapse.collapse import (
    CollapseResult,
    DrainResult,
    apply_collapses_if_needed,
    get_stats,
    init_context_collapse,
    is_context_collapse_enabled,
    is_withheld_prompt_too_long,
    recover_from_overflow,
    reset_context_collapse,
    subscribe,
)
from ccp.services.context_collapse.store import Collapse, CollapseStore, CollapseStats

__all__ = [
    "Collapse",
    "CollapseStore",
    "CollapseStats",
    "CollapseResult",
    "DrainResult",
    "apply_collapses_if_needed",
    "recover_from_overflow",
    "is_withheld_prompt_too_long",
    "is_context_collapse_enabled",
    "init_context_collapse",
    "reset_context_collapse",
    "get_stats",
    "subscribe",
]
