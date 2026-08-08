"""Workflow 常量。对应原版 packages/workflow-engine/src 的硬上限。"""

# 单个 workflow 内同时运行的 agent 上限(默认 3,硬上限 16)
DEFAULT_MAX_CONCURRENCY = 3
MAX_CONCURRENCY = 16

# 一个 workflow 生命周期内 agent() 调用总数上限(防失控)
MAX_TOTAL_AGENTS = 1000

# parallel()/pipeline() 单次接受的 items 数上限(超出显式报错,不静默截断)
MAX_ITEMS_PER_CALL = 4096

# 持久化保留的运行数(cleanupOldRuns 裁剪到这个数)
KEEP_MAX_RUNS = 50

# 工具结果字符上限
WORKFLOW_MAX_RESULT_CHARS = 50_000

# journal 条目缓存上限(防内存膨胀)
JOURNAL_MAX_ENTRIES = 2000

# 工具结果 / 摘要截断
SUMMARY_MAX_CHARS = 500

# 子 agent 默认 max_turns
WORKFLOW_AGENT_MAX_TURNS = 30
