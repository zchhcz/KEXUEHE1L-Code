"""extractMemories 子系统。对应原版 src/services/extractMemories/。

查询循环结束(模型产出无工具调用的最终回复)时,fire-and-forget 派生 forked agent
(maxTurns=5),用受限工具集(Read/Grep/Glob/只读 Bash/memory 目录内 Edit/Write)从
近期消息提取记忆,写入 memdir + 更新 MEMORY.md。

模块:
- can_use_tool.py  createAutoMemCanUseTool(工具裁剪闸,extractMemories/autoDream 共用)
- prompts.py       提取提示词(opener + types + how-to-save)
- __init__.py      execute_extract_memories 入口 + 触发门控
"""

from ccp.services.extract_memories.can_use_tool import create_auto_mem_can_use_tool
from ccp.services.extract_memories.prompts import build_extract_prompt
from ccp.services.extract_memories.runner import execute_extract_memories, should_extract

__all__ = [
    "create_auto_mem_can_use_tool",
    "build_extract_prompt",
    "execute_extract_memories",
    "should_extract",
]
