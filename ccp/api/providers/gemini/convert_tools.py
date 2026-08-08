"""Anthropic 工具 -> Gemini functionDeclarations。对应 @ant/model-provider/providers/gemini/convertTools.ts。

- {name,description,input_schema} -> functionDeclarations[{name,description,parametersJsonSchema}]
- JSON Schema 清洗为 Gemini OpenAPI 子集:类型规范化(const->enum、nullable->['null',...]),
  仅保留 Gemini 支持字段,加 propertyOrdering
- tool_choice:auto->AUTO, any->ANY, tool->ANY+allowedFunctionNames:[name]
"""

from __future__ import annotations

from typing import Any

_ALLOWED_TYPES = {"string", "number", "integer", "boolean", "object", "array", "null"}


def _normalize_type(value: Any) -> str | list | None:
    if isinstance(value, str):
        return value if value in _ALLOWED_TYPES else None
    if isinstance(value, list):
        norm = [v for v in value if isinstance(v, str) and v in _ALLOWED_TYPES]
        unique = list(dict.fromkeys(norm))  # 保序去重
        if not unique:
            return None
        return unique[0] if len(unique) == 1 else unique
    return None


def _infer_type_from_value(value: Any) -> str | None:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (int, float)):
        return "integer" if isinstance(value, int) and not isinstance(value, bool) else "number"
    if isinstance(value, dict):
        return "object"
    return None


def _infer_type_from_enum(values: list) -> str | list | None:
    inferred = [t for t in (_infer_type_from_value(v) for v in values) if t]
    unique = list(dict.fromkeys(inferred))
    if not unique:
        return None
    return unique[0] if len(unique) == 1 else unique


def _add_null(value: str | list | None) -> str | list | None:
    if value is None:
        return ["null"]
    if isinstance(value, list):
        return value if "null" in value else [*value, "null"]
    return value if value == "null" else [value, "null"]


def _sanitize_properties(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    out: dict[str, dict] = {}
    for k, schema in value.items():
        s = sanitize_gemini_json_schema(schema)
        if s:  # 非空
            out[k] = s
    return out or None


def _sanitize_array(value: Any) -> list | None:
    if not isinstance(value, list):
        return None
    out = [s for s in (sanitize_gemini_json_schema(item) for item in value) if s]
    return out or None


def sanitize_gemini_json_schema(schema: Any) -> dict:
    """递归清洗为 Gemini OpenAPI 子集。"""
    if not isinstance(schema, dict):
        return {}

    source: dict[str, Any] = schema
    result: dict[str, Any] = {}
    type_ = _normalize_type(source.get("type"))

    if source.get("const") is not None:
        result["enum"] = [source["const"]]
        if type_ is None:
            type_ = _infer_type_from_value(source["const"])
    elif isinstance(source.get("enum"), list) and source["enum"]:
        result["enum"] = source["enum"]
        if type_ is None:
            type_ = _infer_type_from_enum(source["enum"])

    if type_ is None:
        if isinstance(source.get("properties"), dict):
            type_ = "object"
        elif source.get("items") is not None or source.get("prefixItems") is not None:
            type_ = "array"

    if source.get("nullable") is True:
        type_ = _add_null(type_)

    if type_ is not None:
        result["type"] = type_

    for k in ("title", "description", "format", "pattern"):
        if isinstance(source.get(k), str):
            result[k] = source[k]
    # minimum <- minimum | exclusiveMinimum
    if isinstance(source.get("minimum"), (int, float)) and not isinstance(source["minimum"], bool):
        result["minimum"] = source["minimum"]
    elif isinstance(source.get("exclusiveMinimum"), (int, float)) and not isinstance(
        source["exclusiveMinimum"], bool
    ):
        result["minimum"] = source["exclusiveMinimum"]
    if isinstance(source.get("maximum"), (int, float)) and not isinstance(source["maximum"], bool):
        result["maximum"] = source["maximum"]
    elif isinstance(source.get("exclusiveMaximum"), (int, float)) and not isinstance(
        source["exclusiveMaximum"], bool
    ):
        result["maximum"] = source["exclusiveMaximum"]
    for k in ("minItems", "maxItems", "minLength", "maxLength", "minProperties", "maxProperties"):
        if isinstance(source.get(k), (int, float)) and not isinstance(source[k], bool):
            result[k] = source[k]

    properties = _sanitize_properties(source.get("properties"))
    if properties:
        result["properties"] = properties
        result["propertyOrdering"] = list(properties.keys())

    if isinstance(source.get("required"), list):
        required = [r for r in source["required"] if isinstance(r, str)]
        if required:
            result["required"] = required

    if isinstance(source.get("additionalProperties"), bool):
        result["additionalProperties"] = source["additionalProperties"]
    else:
        ap = sanitize_gemini_json_schema(source.get("additionalProperties"))
        if ap:
            result["additionalProperties"] = ap

    items = sanitize_gemini_json_schema(source.get("items"))
    if items:
        result["items"] = items

    prefix_items = _sanitize_array(source.get("prefixItems"))
    if prefix_items:
        result["prefixItems"] = prefix_items

    any_of = _sanitize_array(source.get("anyOf") if source.get("anyOf") is not None else source.get("oneOf"))
    if any_of:
        result["anyOf"] = any_of

    return result


def _sanitize_function_parameters(schema: Any) -> dict:
    sanitized = sanitize_gemini_json_schema(schema)
    return sanitized if sanitized else {"type": "object", "properties": {}}


def anthropic_tools_to_gemini(tools: list[dict]) -> list[dict]:
    """Anthropic tool schemas -> Gemini tools[{functionDeclarations}]。"""
    decls: list[dict] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        ttype = tool.get("type")
        if ttype is not None and ttype != "custom" and ttype != "function":
            continue
        name = tool.get("name") or ""
        description = tool.get("description") or ""
        # 已是 OpenAI 格式(有 function)取其 parameters
        if "function" in tool and isinstance(tool["function"], dict):
            input_schema = tool["function"].get("parameters") or {"type": "object", "properties": {}}
        else:
            input_schema = tool.get("input_schema") or {"type": "object", "properties": {}}
        decls.append(
            {
                "name": name,
                "description": description,
                "parametersJsonSchema": _sanitize_function_parameters(input_schema),
            }
        )
    return [{"functionDeclarations": decls}] if decls else []


def anthropic_tool_choice_to_gemini(tool_choice: Any) -> dict | None:
    """Anthropic tool_choice -> Gemini toolConfig.functionCallingConfig。"""
    if not isinstance(tool_choice, dict):
        return None
    ttype = tool_choice.get("type")
    if ttype == "auto":
        return {"mode": "AUTO"}
    if ttype == "any":
        return {"mode": "ANY"}
    if ttype == "tool":
        return {
            "mode": "ANY",
            "allowedFunctionNames": [tool_choice["name"]] if isinstance(tool_choice.get("name"), str) else None,
        }
    return None
