"""autoDream / /dream 记忆整合子系统。对应原版 src/services/autoDream/。

/dream:反思性整合 pass,跨近期 session transcript + 现有记忆文件,重组/合并/拆分/修剪/
重索引。手动 /dream 在主循环跑(全工具);自动 auto-dream 后台跑(受限工具 + 时间/会话门控)。

模块:
- consolidation_lock.py  整合锁(mtime=lastConsolidatedAt)+ 会话扫描
- prompts.py             整合提示词(4 阶段:Orient/Gather/Consolidate/Prune)
- __init__.py            门控 + run_auto_dream + /dream 命令提示
"""

from ccp.services.auto_dream.consolidation_lock import (
    list_sessions_touched_since,
    read_last_consolidated_at,
    record_consolidation,
    try_acquire_consolidation_lock,
)
from ccp.services.auto_dream.prompts import build_consolidation_prompt, build_dream_command_prompt
from ccp.services.auto_dream.runner import is_auto_dream_enabled, run_auto_dream

__all__ = [
    "build_consolidation_prompt",
    "build_dream_command_prompt",
    "is_auto_dream_enabled",
    "run_auto_dream",
    "read_last_consolidated_at",
    "record_consolidation",
    "try_acquire_consolidation_lock",
    "list_sessions_touched_since",
]
