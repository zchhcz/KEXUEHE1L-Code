"""Hook prompt/agent 辅助:结构化输出 schema + 参数替换 + JSON 提取/校验。

对应原版 src/utils/hooks/hookHelpers.ts(hookResponseSchema / addArgumentsToPrompt /
createStructuredOutputTool / registerStructuredOutputEnforcement)。

端口适配说明(对齐 Process.md 既定路线):
原版 prompt hook 用 ``outputFormat: json_schema`` 强制模型返回 JSON,agent hook 用
SyntheticOutputTool 工具 + Stop function-hook 强制 + attachment 捕获。端口无这两套
设施,统一改用「prompt 后缀要求 JSON + 文本提取解析」(workflow.py 已验证可用)。
本模块提供该方案共用的 schema/替换/提取/校验工具。
"""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

# ============================================================================
# hookResponseSchema  (对应原版 hookResponseSchema)
# ============================================================================
# prompt/agent hook 的模型返回 schema:ok(必填 bool)+ reason(可选 str)。
# JSON Schema 形式(供 prompt 后缀展示给模型);校验用 validate_hook_response。
HOOK_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "Whether the condition was met"},
        "reason": {"type": "string", "description": "Reason, if the condition was not met"},
    },
    "required": ["ok"],
    "additionalProperties": False,
}


# ============================================================================
# addArgumentsToPrompt  (对应原版 substituteArguments)
# ============================================================================
def add_arguments_to_prompt(prompt: str, json_input: str | None) -> str:
    """把 hook 输入 JSON 替换进 prompt 的 $ARGUMENTS / $ARGUMENTS[n] / $n 占位符。

    对应原版 substituteArguments(content, args):
      - $ARGUMENTS -> 完整 args 原文
      - $ARGUMENTS[0] / $0 -> 第 0 个 shell-token(用 shlex 解析,等价原版 shell-quote)
      - 无占位符且 args 非空 -> 追加 ``\\n\\nARGUMENTS: {args}``
    None/空 args:无占位符时不追加(对齐原版 appendIfNoPlaceholder 仅在 args 真值时追加)。
    shlex 默认不展开 $VAR(等价原版 tryParseShellCommand 的 ``$${key}`` 保留语义)。
    """
    if json_input is None:
        return prompt
    # 解析为 shell token(对齐原版 parseArguments)。失败回退空白切分。
    try:
        parsed_args = shlex.split(json_input)
    except ValueError:
        parsed_args = [t for t in json_input.split() if t]
    original = prompt
    content = prompt

    # $ARGUMENTS[n] -> 第 n 个 token
    def _indexed(match: re.Match) -> str:
        idx = int(match.group(1))
        return parsed_args[idx] if 0 <= idx < len(parsed_args) else ""

    content = re.sub(r"\$ARGUMENTS\[(\d+)\]", _indexed, content)

    # $n 简写(后接非 word 字符,避免误伤 $name 形变量)
    def _short(match: re.Match) -> str:
        idx = int(match.group(1))
        return parsed_args[idx] if 0 <= idx < len(parsed_args) else ""

    content = re.sub(r"\$(\d+)(?!\w)", _short, content)

    # $ARGUMENTS -> 完整原文
    content = content.replace("$ARGUMENTS", json_input)

    # 无占位符且 args 非空 -> 追加(对齐原版 appendIfNoPlaceholder)
    if content == original and json_input:
        content = content + f"\n\nARGUMENTS: {json_input}"
    return content


# ============================================================================
# extract_json_object  (对应原版 extractStructuredOutput)
# ============================================================================
def extract_json_object(text: str) -> dict | None:
    """从模型文本提取首个 JSON 对象:先剥 markdown fence,再花括号配平取首个对象。

    原实现位于 workflow.py::_extract_structured_output,此处提升为模块级通用函数
    供 hooks 与 workflow 复用(消除重复)。
    """
    # 剥 ```lang\n...\n```
    fence = re.search(r"```[\t ]*[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n?```", text)
    candidate = fence.group(1) if fence else text
    # 直接 json.loads 整段
    try:
        v = json.loads(candidate.strip())
        if isinstance(v, dict):
            return v
    except (json.JSONDecodeError, ValueError):
        pass
    # 花括号配平扫描
    start = candidate.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(candidate)):
        c = candidate[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                chunk = candidate[start : i + 1]
                try:
                    v = json.loads(chunk)
                    if isinstance(v, dict):
                        return v
                except (json.JSONDecodeError, ValueError):
                    return None
    return None


# ============================================================================
# validate_hook_response  (对应原版 hookResponseSchema().safeParse(json))
# ============================================================================
def validate_hook_response(data: Any) -> dict | None:
    """校验数据是否符合 hookResponseSchema({ok: bool, reason?: str})。

    通过返回 ``{"ok": bool, "reason": str | None}``;不符合返回 None。
    对应原版 ``hookResponseSchema().safeParse(json)`` 的 success/data 语义。
    reason 缺失时规范化为 None(对齐原版 optional)。
    """
    if not isinstance(data, dict):
        return None
    ok = data.get("ok")
    if not isinstance(ok, bool):
        return None
    reason = data.get("reason")
    if reason is not None and not isinstance(reason, str):
        return None
    return {"ok": ok, "reason": reason}
