"""ccp.tools 子包。工具实现,对应原版 packages/builtin-tools/src/tools/。"""

from ccp.tools.common import (
    MAX_RESULT_SIZE_BASH,
    MAX_RESULT_SIZE_READ,
    apply_result_budget,
    truncate_output,
)
from ccp.tools.registry import (
    find_tool_by_name,
    get_all_base_tools,
    get_tools,
)

__all__ = [
    "MAX_RESULT_SIZE_BASH",
    "MAX_RESULT_SIZE_READ",
    "apply_result_budget",
    "truncate_output",
    "find_tool_by_name",
    "get_all_base_tools",
    "get_tools",
]
