"""ccp.permissions 子包。权限模型对应原版 src/utils/permissions/ + src/types/permissions.ts。"""

from ccp.permissions.modes import (
    EXTERNAL_PERMISSION_MODES,
    INTERNAL_PERMISSION_MODES,
    PermissionBehavior,
    PermissionMode,
    PermissionResult,
    PermissionResultAllow,
    PermissionResultDeny,
    PermissionResultAsk,
    PermissionResultPassthrough,
    PermissionRule,
    PermissionRuleSource,
    PermissionRuleValue,
    ToolPermissionContext,
    get_empty_tool_permission_context,
)

__all__ = [
    "EXTERNAL_PERMISSION_MODES",
    "INTERNAL_PERMISSION_MODES",
    "PermissionBehavior",
    "PermissionMode",
    "PermissionResult",
    "PermissionResultAllow",
    "PermissionResultDeny",
    "PermissionResultAsk",
    "PermissionResultPassthrough",
    "PermissionRule",
    "PermissionRuleSource",
    "PermissionRuleValue",
    "ToolPermissionContext",
    "get_empty_tool_permission_context",
]
