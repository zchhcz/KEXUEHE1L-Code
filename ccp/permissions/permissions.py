"""权限规则匹配引擎。对应原版 src/utils/permissions/permissions.ts。

8 层来源优先级(低->高):userSettings < projectSettings < localSettings < flagSettings
  < policySettings < cliArg < command < session
每个来源维护 allow/ask/deny 三类规则。
三维度匹配:工具名 / Bash 命令模式 / 文件路径。
PermissionMode 兜底:plan(只读放行/写拒绝)/ acceptEdits(工作区编辑放行)/
  bypassPermissions(全放行)/ default(规则裁决,无规则则只读放行/非只读询问)。
"""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
from typing import Iterable

from ccp.Tool import Tool, ToolUseContext
from ccp.permissions.modes import (
    PermissionBehavior,
    PermissionResult,
    PermissionResultAllow,
    PermissionResultAsk,
    PermissionResultDeny,
    PermissionResultPassthrough,
    RULE_SOURCE_PRIORITY,
    ToolPermissionContext,
)


def check_tool_permission(tool: Tool, args: dict, context: ToolUseContext) -> PermissionResult:
    """主权限裁决入口。返回 allow/deny/ask。

    顺序对齐原版 hasPermissionsToUseToolInner(S5 修复):
      1a deny 规则 -> 1b ask 规则 -> 1c tool.checkPermissions ->
      1d safetyCheck(bypass-immune) -> 2a bypass -> 2b allow 规则 ->
      3 passthrough(plan/acceptEdits/default 兜底)。
    关键:deny/ask 规则在 bypass 之前生效,用户配的 Bash(rm *) deny 即使
    --dangerously-skip-permissions 也会拒绝。

    M4 修复:dontAsk 模式把后续所有 ask 转为 deny(无弹窗);auto 模式仍走默认
    通道(需 yolo classifier + denial tracking 回退,待 P5+ 接入)。
    M10 修复:tool.checkPermissions 返回 passthrough 视为"无意见"继续后续裁决
    (与 allow 区分:allow 是工具明确放行跳过通用规则,passthrough 交由通用规则)。
    """
    pctx = context.tool_permission_context
    mode: str = pctx.mode if pctx else "default"

    # 1a. deny 规则 -- 最高优先,即使 bypass 也生效
    if _match_rules_for_behavior(tool, args, pctx, "deny"):
        return PermissionResultDeny(
            message="Denied by permission rule.", decision_reason="rule"
        )

    # 1b. ask 规则 -- 在 bypass 之前生效
    if _match_rules_for_behavior(tool, args, pctx, "ask"):
        # M4:dontAsk 模式把 ask 转 deny(无弹窗,非交互场景用)
        if mode == "dontAsk":
            return PermissionResultDeny(
                message="Denied: dontAsk mode converts ask to deny.",
                decision_reason="mode",
            )
        return PermissionResultAsk(
            message="This action requires confirmation.", decision_reason="rule"
        )

    # 1c. tool.checkPermissions(工具自检,如 plan 模式工具/未读先 Edit 状态校验)
    # 约定(同 orchestration._check_permissions):Allow 视为"无意见"继续后续裁决,
    # 仅 Deny/Ask 短路。基类 check_permissions 默认返回 Allow -> 不短路。
    # M10:passthrough 也视为"无意见"继续(显式表达工具不裁决)。
    check_fn = getattr(tool, "check_permissions", None)
    if callable(check_fn):
        try:
            res = check_fn(args, context)
        except Exception:
            res = None
        if res is not None and getattr(res, "behavior", None) not in ("allow", "passthrough"):
            return res

    # 1d. safetyCheck: requiresUserInteraction 工具即使 bypass 也 ask(bypass-immune)
    if _requires_user_interaction(tool, args):
        # M4:dontAsk 模式下 requires_user_interaction 也转 deny
        if mode == "dontAsk":
            return PermissionResultDeny(
                message="Denied: dontAsk mode; tool requires user interaction.",
                decision_reason="mode",
            )
        return PermissionResultAsk(
            message="This tool requires user interaction.", decision_reason="safetyCheck"
        )

    # 2a. bypass: 全放行(需显式 --dangerously-skip-permissions)
    if mode == "bypassPermissions" and (pctx is None or pctx.is_bypass_permissions_mode_available):
        return PermissionResultAllow(decision_reason="mode")

    # 2b. allow 规则
    if _match_rules_for_behavior(tool, args, pctx, "allow"):
        return PermissionResultAllow(decision_reason="rule")

    # 3. passthrough: 按 mode 兜底
    # plan 模式:只读放行,非只读拒绝
    if mode == "plan":
        if tool.is_read_only(args):
            return PermissionResultAllow(decision_reason="mode")
        return PermissionResultDeny(
            message="Plan mode is active: only read-only tools are allowed.",
            decision_reason="mode",
        )

    # 后台 agent 无法弹 UI -> 非只读直接拒
    if pctx and pctx.should_avoid_permission_prompts and not tool.is_read_only(args):
        return PermissionResultDeny(
            message="Cannot prompt for permission in this context.",
            decision_reason="mode",
        )

    # acceptEdits:工作区内文件编辑放行
    if mode == "acceptEdits" and _is_edit_in_working_dir(tool, args, context):
        return PermissionResultAllow(decision_reason="mode")

    # M4:dontAsk 模式兜底 -- 只读放行,非只读转 deny(不弹窗)
    if mode == "dontAsk":
        if tool.is_read_only(args):
            return PermissionResultAllow(decision_reason="mode")
        return PermissionResultDeny(
            message="Denied: dontAsk mode denies non-readonly tools without prompt.",
            decision_reason="mode",
        )

    # default 兜底:只读放行,非只读询问
    if tool.is_read_only(args):
        return PermissionResultAllow(decision_reason="mode")
    return PermissionResultAsk(
        message=f"Permission needed for {tool.name}.", decision_reason="mode"
    )


def _requires_user_interaction(tool: Tool, args: dict) -> bool:
    """safetyCheck 的 bypass-immune 部分:某些工具即使 bypass 也需 ask。

    对应原版 requiresUserInteraction/safetyCheck。端口中若工具暴露
    requires_user_interaction(args) -> bool 则尊重之;默认无(返回 False)。"""
    fn = getattr(tool, "requires_user_interaction", None)
    if not callable(fn):
        return False
    try:
        return bool(fn(args))
    except Exception:
        return False


def _match_rules_for_behavior(tool: Tool, args: dict, pctx: ToolPermissionContext | None, behavior: str) -> bool:
    """跨 8 来源匹配指定 behavior 的规则。返回 True(匹配)/False(未匹配)。

    按原版 getDenyRules/...flatMap + find 语义:按 PERMISSION_RULE_SOURCES
    顺序(低->高)展开,首个匹配来源返回(M1 修复:原版低优先级来源先,
    非复刻旧 reversed 高优先级先)。deny/ask 已在 check_tool_permission 中
    先于 allow 单独裁决,故同 behavior 跨来源的行为差异不影响 deny>allow 序。"""
    if pctx is None:
        return False
    rules = _rules_for_behavior(pctx, behavior)
    for source in RULE_SOURCE_PRIORITY:  # 低->高,首个匹配返回
        src_rules = rules.get(source, {})
        if _match_source(tool, args, src_rules):
            return True
    return False


def _rules_for_behavior(pctx: ToolPermissionContext, behavior: PermissionBehavior) -> dict:
    if behavior == "allow":
        return pctx.always_allow_rules
    if behavior == "deny":
        return pctx.always_deny_rules
    return pctx.always_ask_rules


def _match_source(tool: Tool, args: dict, src_rules: dict[str, list]) -> bool:
    """匹配单个来源下的规则。返回 True(匹配)/False(未匹配)。

    原版按工具名精确匹配键,无 `*` 通配工具名、无 "Edit" 特殊逻辑(M1 修复:
    去掉复刻凭空添加的 `*` 与 Edit 拼接)。规则值 None 表示整工具匹配,
    非空字符串表示命令模式/路径限定。"""
    contents = src_rules.get(tool.name)
    if not contents:
        return False
    for content in contents:
        if content is None:
            return True  # 整工具匹配(无内容限定)
        if _match_rule_content(tool, args, content):
            return True
    return False


def _match_rule_content(tool: Tool, args: dict, content: str) -> bool:
    """单条规则内容匹配(命令模式 / 路径)。"""
    from ccp.constants.tools import BASH_TOOL_NAME

    if tool.name == BASH_TOOL_NAME:
        cmd = args.get("command", "")
        return _match_command_pattern(cmd, content)
    # 文件工具:路径匹配
    if "file_path" in args:
        return _match_path(args["file_path"], content)
    if "path" in args:
        return _match_path(args["path"], content)
    return fnmatch.fnmatch(tool.name, content)


def _match_command_pattern(command: str, pattern: str) -> bool:
    """Bash 命令模式匹配。对应原版 preparePermissionMatcher(tree-sitter AST 拆
    compound)后对每个子命令做 prefix/wildcard 匹配。

    M2 修复:原复刻只 shlex 取首 token,不拆 compound,导致 `Bash(git *)` allow
    匹配 `cd /tmp && git status` 时取首 token "cd" 失败走 default ask。现按
    &&/||/;/| 拆分子命令(引号内分隔符不计),任一子命令匹配即放行。"""
    for sub in _split_compound(command):
        if _match_single_command(sub, pattern):
            return True
    return False


def _split_compound(command: str) -> list[str]:
    """按 shell 控制符 &&/||/;/| 拆分 compound 命令,引号内分隔符不计。

    端口简化(原版用 tree-sitter AST);不处理 $() 反引号分组内的分隔符。"""
    parts: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(command)
    quote: str | None = None
    while i < n:
        c = command[i]
        if quote:
            cur.append(c)
            if c == quote:
                quote = None
            i += 1
            continue
        if c in ('"', "'"):
            quote = c
            cur.append(c)
            i += 1
            continue
        if c == "&" and i + 1 < n and command[i + 1] == "&":
            parts.append("".join(cur)); cur = []; i += 2; continue
        if c == "|" and i + 1 < n and command[i + 1] == "|":
            parts.append("".join(cur)); cur = []; i += 2; continue
        if c in (";", "|"):
            parts.append("".join(cur)); cur = []; i += 1; continue
        cur.append(c)
        i += 1
    if cur:
        parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def _match_single_command(command: str, pattern: str) -> bool:
    """单条命令对单个 pattern 的匹配。"""
    try:
        parts = shlex.split(command, posix=(os.name != "nt"))
    except Exception:
        parts = command.split()
    if not parts:
        return False
    first = parts[0]
    # pattern 如 "git *" -> 匹配 git 子命令
    if pattern.endswith(" *"):
        prefix = pattern[:-2]
        return first == prefix or command.startswith(prefix + " ")
    return fnmatch.fnmatch(command, pattern) or first == pattern


def _match_path(path: str, pattern: str) -> bool:
    """路径 glob 匹配(对应原版 matchWildcardPattern / micromatch)。

    M3 修复:原复刻用 fnmatch + `pat.replace("/**","")`,对 `**/test/**`、
    `**/.env` 等含 `**` 的模式几乎恒 false(`**/test` -> `norm.startswith("**/test/")`)。
    现用 glob->regex 正确处理 `**`(任意层级,含分隔符)与 `*`(单层,不含分隔符)。"""
    norm = path.replace("\\", "/")
    pat = pattern.replace("\\", "/")
    if pat.startswith("~"):
        pat = os.path.expanduser(pat).replace("\\", "/")
    if pat.startswith("./"):
        pat = pat[2:]
    regex = _glob_to_regex(pat)
    return re.fullmatch(regex, norm) is not None


def _glob_to_regex(pat: str) -> str:
    """glob -> regex 翻译(路径感知)。

    - `**/` -> `(?:.*/)?`(零或多层目录前缀,尾斜杠可选)
    - `**`(末尾) -> `.*`(任意,含分隔符)
    - `*` -> `[^/]*`(单层,不含分隔符)
    - `?` -> `[^/]`
    其余字符按字面转义。不支持 `{a,b}` brace(原版 micromatch 支持,端口简化)。"""
    out: list[str] = []
    i = 0
    n = len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            if i + 1 < n and pat[i + 1] == "*":
                if i + 2 < n and pat[i + 2] == "/":
                    out.append("(?:.*/)?")  # **/  零或多层目录
                    i += 3
                else:
                    out.append(".*")  # ** 末尾,任意
                    i += 2
            else:
                out.append("[^/]*")  # * 单层
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "/":
            out.append("/")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def _is_edit_in_working_dir(tool: Tool, args: dict, context: ToolUseContext) -> bool:
    """判断编辑是否在工作区内(acceptEdits 模式)。"""
    path = args.get("file_path") or args.get("path") or ""
    if not path:
        return False
    cwd = context.cwd or os.getcwd()
    try:
        ap = os.path.abspath(os.path.expanduser(path))
        return ap.startswith(os.path.abspath(cwd))
    except Exception:
        return False


def make_can_use_tool_callback(prompt_fn=None, *, auto_allow: bool = False):
    """构造 can_use_tool 回调。

    - prompt_fn(tool, args, message) -> 'allow'/'deny'  交互式确认(REPL 注入)
    - auto_allow=True: 非交互(print 模式)直接放行
    """
    from ccp.permissions import PermissionResultAllow, PermissionResultAsk

    async def can_use_tool(tool, args, context, perm):
        if auto_allow:
            return PermissionResultAllow()
        # bypass/已 allow 的不弹
        if perm is None or perm.behavior == "allow":
            return PermissionResultAllow()
        if perm.behavior == "deny":
            return PermissionResultDeny(message=perm.message or "denied")
        # ask -> 调 prompt_fn
        if prompt_fn is not None:
            try:
                decision = prompt_fn(tool, args, perm.message or "")
            except Exception:
                decision = "deny"
            if decision == "allow":
                return PermissionResultAllow()
            return PermissionResultDeny(message="User denied the tool call.")
        # 无 prompt_fn:非交互默认放行只读,拒绝非只读
        if tool.is_read_only(args):
            return PermissionResultAllow()
        return PermissionResultDeny(message="No interactive prompt available; denied by default.")

    return can_use_tool


# ============================================================================
# 权限上下文装配  (对应原版 getToolPermissionContext)
# ============================================================================
def _parse_permission_rule(rule: str) -> tuple[str, str | None]:
    """解析权限规则字符串为 (tool_name, rule_content|None)。

    对应原版规则解析:
    - "Bash(rm *)"            -> ("Bash", "rm *")
    - "Edit(/etc/**)"        -> ("Edit", "/etc/**")
    - "Read"                  -> ("Read", None)   # 整工具匹配(无内容限定)
    - "WebFetch(domain:x)"   -> ("WebFetch", "domain:x")
    rule_content 为 None 表示整工具匹配(_match_source 中 content is None -> True)。
    """
    if not rule:
        return ("", None)
    rule = rule.strip()
    if "(" in rule and rule.endswith(")"):
        i = rule.index("(")
        tool = rule[:i].strip()
        content = rule[i + 1:-1].strip()
        return (tool, content or None)
    return (rule, None)


def build_tool_permission_context(
    settings,
    *,
    permission_mode: str = "default",
    should_avoid_permission_prompts: bool = False,
) -> ToolPermissionContext:
    """从 settings 构造 ToolPermissionContext。

    对应原版 getToolPermissionContext:把 settings.permissions 的 allow/deny/ask
    规则列表解析后填入 pctx。

    本端口 get_initial_settings 已合并 user/project/local 三层,故统一归入
    userSettings 来源 -- 行为裁决顺序(deny>ask>allow)与来源无关,单桶不影响
    正确性;session/command 来源留空供运行时动态添加(如 /permissions 交互)。

    RC-3/M5 根因修复:原 ToolUseContext.tool_permission_context 恒为空默认值
    (mode="default"、三类规则皆空),致 settings.json 的 allow/deny/ask 规则
    与非 default 模式(plan/bypassPermissions/acceptEdits/dontAsk)全部失效。
    """
    pctx = ToolPermissionContext()
    pctx.mode = permission_mode or "default"
    pctx.should_avoid_permission_prompts = should_avoid_permission_prompts
    if settings is None:
        return pctx
    perms = getattr(settings, "permissions", None) or {}
    # perms: {"allow": [str,...], "deny": [str,...], "ask": [str,...]}
    behavior_to_attr = (
        ("allow", "always_allow_rules"),
        ("deny", "always_deny_rules"),
        ("ask", "always_ask_rules"),
    )
    for behavior, attr in behavior_to_attr:
        rule_strs = perms.get(behavior, []) if isinstance(perms, dict) else None
        if not rule_strs:
            continue
        bucket: dict[str, list[str | None]] = {}
        for s in rule_strs:
            tool_name, content = _parse_permission_rule(s)
            if not tool_name:
                continue
            bucket.setdefault(tool_name, []).append(content)
        if bucket:
            getattr(pctx, attr)["userSettings"] = bucket
    return pctx
