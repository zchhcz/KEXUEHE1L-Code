"""权限模式与规则类型。严格对应原版 src/types/permissions.ts。

8 层规则来源优先级(低->高):
  userSettings -> projectSettings -> localSettings -> flagSettings
  -> policySettings -> cliArg -> command -> session
每个来源维护 alwaysAllowRules / alwaysAskRules / alwaysDenyRules。
权限行为三选一: allow / deny / ask。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# ============================================================================
# 权限模式  (对应原版 PermissionMode)
# ============================================================================
EXTERNAL_PERMISSION_MODES = (
    "acceptEdits",
    "bypassPermissions",
    "default",
    "dontAsk",
    "plan",
)
# 用户可寻址的运行时模式集合(auto 始终可用)
INTERNAL_PERMISSION_MODES = (*EXTERNAL_PERMISSION_MODES, "auto")

PermissionMode = Literal[
    "default",
    "acceptEdits",
    "plan",
    "bypassPermissions",
    "dontAsk",
    "auto",
    "bubble",
]

PermissionBehavior = Literal["allow", "deny", "ask", "passthrough"]

# ============================================================================
# 规则来源与规则  (对应原版 PermissionRuleSource / PermissionRule / PermissionRuleValue)
# ============================================================================
PermissionRuleSource = Literal[
    "userSettings",
    "projectSettings",
    "localSettings",
    "flagSettings",
    "policySettings",
    "cliArg",
    "command",
    "session",
]

# 来源优先级(后者覆盖前者),索引越小优先级越低
RULE_SOURCE_PRIORITY: tuple[PermissionRuleSource, ...] = (
    "userSettings",
    "projectSettings",
    "localSettings",
    "flagSettings",
    "policySettings",
    "cliArg",
    "command",
    "session",
)


@dataclass(frozen=True)
class PermissionRuleValue:
    """一条权限规则的值:指定工具名 + 可选内容(命令模式/路径)。"""

    tool_name: str
    rule_content: str | None = None


@dataclass(frozen=True)
class PermissionRule:
    """带来源与行为的权限规则。"""

    source: PermissionRuleSource
    rule_behavior: PermissionBehavior
    rule_value: PermissionRuleValue


# ============================================================================
# 权限裁决结果  (对应原版 PermissionResult)
# ============================================================================
@dataclass
class PermissionResultAllow:
    behavior: Literal["allow"] = "allow"
    updated_input: dict | None = None  # 规则可改写输入(如路径规范化)
    message: str | None = None
    # M10:决策审计来源(rule/safetyCheck/mode/hook/classifier),原版 decisionReason
    decision_reason: str | None = None
    # M10:权限弹窗快捷选项,原版 suggestions
    suggestions: list[str] | None = None


@dataclass
class PermissionResultDeny:
    behavior: Literal["deny"] = "deny"
    message: str = ""  # 拒绝原因,会回传给模型
    # M10:决策审计来源
    decision_reason: str | None = None
    suggestions: list[str] | None = None


@dataclass
class PermissionResultAsk:
    behavior: Literal["ask"] = "ask"
    message: str | None = None  # 询问时展示给用户的说明
    # M10:决策审计来源
    decision_reason: str | None = None
    suggestions: list[str] | None = None


@dataclass
class PermissionResultPassthrough:
    """M10:工具自检"无意见",交由通用规则引擎裁决。

    对应原版 passthrough behavior:工具不想自己裁决,把决定权交给通用权限系统。
    与 allow 的区别:allow 是工具明确放行(跳过通用规则);passthrough 是工具
    无意见,继续走 deny/ask/allow 规则与 mode 兜底。"""
    behavior: Literal["passthrough"] = "passthrough"
    updated_input: dict | None = None
    message: str | None = None
    decision_reason: str | None = None
    suggestions: list[str] | None = None


PermissionResult = (
    PermissionResultAllow
    | PermissionResultDeny
    | PermissionResultAsk
    | PermissionResultPassthrough
)


# ============================================================================
# 工具权限上下文  (对应原版 ToolPermissionContext)
# ============================================================================
# 每个来源 -> 该来源下 (toolName -> [ruleContent|None, ...])
RulesBySource = dict[PermissionRuleSource, dict[str, list[str | None]]]


@dataclass
class ToolPermissionContext:
    """工具调用时的权限上下文。"""

    mode: PermissionMode = "default"
    additional_working_directories: dict[str, dict] = field(default_factory=dict)
    # 三类规则,按来源分组
    always_allow_rules: RulesBySource = field(default_factory=dict)
    always_deny_rules: RulesBySource = field(default_factory=dict)
    always_ask_rules: RulesBySource = field(default_factory=dict)
    is_bypass_permissions_mode_available: bool = True
    # 后台 agent 等无法弹 UI 时,自动拒绝
    should_avoid_permission_prompts: bool = False


def get_empty_tool_permission_context() -> ToolPermissionContext:
    """空权限上下文(对应原版 getEmptyToolPermissionContext)。"""
    return ToolPermissionContext()
