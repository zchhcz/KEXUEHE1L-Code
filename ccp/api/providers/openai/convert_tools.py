"""Anthropic 工具 -> OpenAI 函数调用格式。对应 @ant/model-provider/shared/openaiConvertTools.ts。

- {name, description, input_schema} -> {type:function, function:{name, description, parameters}}
- ``cache_control`` / ``defer_loading`` 等 Anthropic 字段剥离
- JSON Schema ``const`` -> ``enum:[v]``(许多 OpenAI 兼容端点不支持 const)
- tool_choice:auto->"auto", any->"required", tool->{type:function,function:{name}}
"""

from __future__ import annotations

import copy
from typing import Any

_OBJ_KEYS = ("properties", "definitions", "$defs", "patternProperties")
_SINGLE_KEYS = ("items", "additionalProperties", "not", "if", "then", "else", "contains", "propertyNames")
_ARRAY_KEYS = ("anyOf", "oneOf", "allOf")


def anthropic_tools_to_openai(tools: list[dict]) -> list[dict]:
    """Anthropic tool schemas -> OpenAI tools。"""
    out: list[dict] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        # 仅转标准 custom 工具(跳过 server 工具如 computer_use)
        ttype = tool.get("type")
        if ttype is not None and ttype != "custom" and ttype != "function":
            continue
        name = tool.get("name") or ""
        # 已经是 OpenAI 格式(含 function 字段)则透传 sanitize
        if "function" in tool and isinstance(tool["function"], dict):
            fn = tool["function"]
            out.append(
                {
                    "type": "function",
                    "function": {
                        "name": fn.get("name", name),
                        "description": fn.get("description", ""),
                        "parameters": sanitize_json_schema(
                            fn.get("parameters") or {"type": "object", "properties": {}}
                        ),
                    },
                }
            )
            continue
        description = tool.get("description") or ""
        input_schema = tool.get("input_schema") or {"type": "object", "properties": {}}
        out.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": sanitize_json_schema(input_schema),
                },
            }
        )
    return out


def sanitize_json_schema(schema: Any) -> dict:
    """递归清洗 JSON Schema 供 OpenAI 兼容端点(const->enum)。"""
    if not isinstance(schema, dict):
        return schema
    result = copy.deepcopy(schema)
    # const -> enum:[v]
    if "const" in result:
        result["enum"] = [result["const"]]
        del result["const"]
    # 嵌套对象 schema
    for key in _OBJ_KEYS:
        nested = result.get(key)
        if isinstance(nested, dict):
            result[key] = {
                k: sanitize_json_schema(v) if isinstance(v, dict) else v
                for k, v in nested.items()
            }
    # 单 schema 键
    for key in _SINGLE_KEYS:
        nested = result.get(key)
        if isinstance(nested, dict):
            result[key] = sanitize_json_schema(nested)
    # 数组 schema 键
    for key in _ARRAY_KEYS:
        nested = result.get(key)
        if isinstance(nested, list):
            result[key] = [
                sanitize_json_schema(item) if isinstance(item, dict) else item for item in nested
            ]
    return result


def anthropic_tool_choice_to_openai(tool_choice: Any) -> Any:
    """Anthropic tool_choice -> OpenAI tool_choice。"""
    if not isinstance(tool_choice, dict):
        return None
    ttype = tool_choice.get("type")
    if ttype == "auto":
        return "auto"
    if ttype == "any":
        return "required"
    if ttype == "tool":
        return {"type": "function", "function": {"name": tool_choice.get("name")}}
    return None
