"""MCPTool 与 LSPTool。对应原版 packages/builtin-tools/src/tools/MCPTool/ + LSPTool/。

MCPTool:单个 MCP 服务器工具的占位与执行器。MCP 工具由 mcp_clients 注入,
   其 input_schema 用 input_json_schema(JSON schema 直传,不走 pydantic)。
LSPTool:语言服务器协议操作(定义/引用/悬停/符号)。需配置 LSP 服务器,
   P2 未配置时返回友好错误。
"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import LSP_TOOL_NAME, MCP_TOOL_NAME

# ── MCPTool ────────────────────────────────────────────────────────────────────
class MCPToolInput(BaseModel):
    model_config = {"extra": "allow"}  # MCP 工具参数任意,由具体 server 定


class MCPTool(Tool):
    """对应原版 MCPTool。prompt/description 由 mcpClient 覆盖;此处为占位基类。

    实际的 MCP 工具实例由 mcp 客户端在运行时动态创建(每个 server 工具一个
    Tool 子类实例),设 is_mcp=True + mcp_info={serverName, toolName} +
    input_json_schema。本类提供 call 分发到 mcp_client。
    """

    name = MCP_TOOL_NAME
    max_result_size_chars = 100_000
    is_mcp = True
    input_schema = MCPToolInput

    async def description(self, input_: dict, options: dict) -> str:
        server = (self.mcp_info or {}).get("serverName", "")
        tool = (self.mcp_info or {}).get("toolName", "")
        return f"MCP tool {tool} from server {server}" if server else "MCP tool"

    async def prompt(self) -> str:
        return ""

    def is_read_only(self, input_: dict) -> bool:
        return False

    def is_concurrency_safe(self, input_: dict) -> bool:
        return False

    async def call(self, args, context, can_use_tool=None, parent_message=None, on_progress=None) -> ToolResult:
        mcp_info = self.mcp_info or {}
        server_name = mcp_info.get("serverName")
        tool_name = mcp_info.get("toolName")
        clients = getattr(context, "mcp_clients", None) or []
        client = next((c for c in clients if getattr(c, "name", None) == server_name), None)
        if client is None or not hasattr(client, "call_tool"):
            return ToolResult(
                data=f"MCP server '{server_name}' not connected. Tool '{tool_name}' cannot be invoked."
            )
        try:
            result = await client.call_tool(tool_name, args)
            return ToolResult(data=result)
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"MCP tool '{tool_name}' error: {e}")


def make_mcp_tool(server_name: str, tool_name: str, description: str,
                  input_json_schema: dict) -> MCPTool:
    """工厂:为单个 MCP server 工具创建 Tool 实例。对应原版 MCP 工具动态注册。"""
    tool = MCPTool()
    tool.name = f"mcp__{server_name}__{tool_name}"
    tool.mcp_info = {"serverName": server_name, "toolName": tool_name}
    tool.input_json_schema = input_json_schema
    # 覆盖 description(存为属性供 build_tool_schemas 取用)
    tool._mcp_description = description
    return tool


# 覆盖 description 用 _mcp_description
_orig_desc = MCPTool.description


async def _mcp_desc(self, input_, options):
    return getattr(self, "_mcp_description", "") or await _orig_desc(self, input_, options)


MCPTool.description = _mcp_desc  # type: ignore[assignment]


# ── LSPTool ────────────────────────────────────────────────────────────────────
LSP_OPERATIONS = (
    "goToDefinition", "findReferences", "hover", "documentSymbol",
    "workspaceSymbol", "goToImplementation", "prepareCallHierarchy",
    "incomingCalls", "outgoingCalls",
)


class LSPInput(BaseModel):
    operation: str = Field(..., description="The LSP operation to perform")
    filePath: str = Field(..., description="The absolute or relative path to the file")
    line: int = Field(..., description="The line number (1-based, as shown in editors)", gt=0)
    character: int = Field(..., description="The character offset (1-based, as shown in editors)", gt=0)


_LSP_PROMPT = (
    "Interact with Language Server Protocol (LSP) servers to get code intelligence features.\n\n"
    "Supported operations:\n"
    "- goToDefinition: Find where a symbol is defined\n"
    "- findReferences: Find all references to a symbol\n"
    "- hover: Get hover information (documentation, type info) for a symbol\n"
    "- documentSymbol: Get all symbols (functions, classes, variables) in a document\n"
    "- workspaceSymbol: Search for symbols across the entire workspace\n"
    "- goToImplementation: Find implementations of an interface or abstract method\n"
    "- prepareCallHierarchy: Get call hierarchy item at a position (functions/methods)\n"
    "- incomingCalls: Find all functions/methods that call the function at a position\n"
    "- outgoingCalls: Find all functions/methods called by the function at a position\n\n"
    "All operations require:\n"
    "- filePath: The file to operate on\n"
    "- line: The line number (1-based, as shown in editors)\n"
    "- character: The character offset (1-based, as shown in editors)\n\n"
    "Note: LSP servers must be configured for the file type. If no server is available, an error will be returned."
)


class LSPTool(Tool):
    name = LSP_TOOL_NAME
    search_hint = "code intelligence (definitions, references, symbols, hover)"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = LSPInput

    def is_enabled(self) -> bool:
        return os.environ.get("ENABLE_LSP_TOOL", "").lower() in ("1", "true", "yes", "on")

    async def description(self, input_: dict, options: dict) -> str:
        return "Interact with Language Server Protocol (LSP) servers"

    async def prompt(self) -> str:
        return _LSP_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        op = (input_ or {}).get("operation")
        if op not in LSP_OPERATIONS:
            return ValidationResult.fail(f"operation must be one of: {', '.join(LSP_OPERATIONS)}")
        return ValidationResult.ok()

    async def call(self, args, context, can_use_tool=None, parent_message=None, on_progress=None) -> ToolResult:
        # P2:LSP 服务器未接入。返回友好提示,引导用 Grep/Glob 替代。
        op = args["operation"]
        path = args["filePath"]
        return ToolResult(
            data=f"No LSP server configured for {path}. The LSP tool requires a running language server "
            f"(set ENABLE_LSP_TOOL=1 and configure a server) for operation '{op}'. "
            "Use Grep/Glob/Read as fallback for code navigation."
        )
