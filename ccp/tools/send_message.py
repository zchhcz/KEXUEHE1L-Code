"""SendMessage 工具。对应原版 packages/builtin-tools/src/tools/SendMessageTool/。

向其他 agent 发消息(teammate 名 / "*" 广播 / agentId)。
- 普通文本消息投递到收件人邮箱(in-process)
- 若 to 匹配后台 agent 任务 id,resume 该 agent 从其 transcript 继续
- 协议消息(shutdown_request/response, plan_approval_response)按 type 处理
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import SEND_MESSAGE_TOOL_NAME

TEAM_LEAD_NAME = "main"


class SendMessageInput(BaseModel):
    to: str = Field(..., description='Recipient: teammate name, or "*" for broadcast to all teammates')
    summary: str | None = Field(None, description="A 5-10 word summary shown as a preview in the UI (required when message is a string).")
    message: str | dict = Field(..., description="Plain text message content, or a structured protocol message object.")


_PROMPT = (
    "# SendMessage\n\n"
    "Send a message to another agent.\n\n"
    '```json\n{"to": "researcher", "summary": "assign task 1", "message": "start on task #1"}\n```\n\n'
    "| `to` | |\n"
    "|---|---|\n"
    '| `"researcher"` | Teammate by name |\n'
    '| `"main"` | The main conversation (background subagents only) |\n'
    '| `"*"` | Broadcast to all teammates - expensive (linear in team size), use only when everyone genuinely needs it |\n\n'
    "Your plain text output is NOT visible to other agents - to communicate, you MUST call this tool. "
    "Messages from teammates are delivered automatically; you don't check an inbox. Refer to teammates by name, "
    "never by UUID. When relaying, don't quote the original - it's already rendered to the user.\n\n"
    "## Protocol responses (legacy)\n\n"
    'If you receive a JSON message with `type: "shutdown_request"` or `type: "plan_approval_request"`, respond '
    "with the matching `_response` type - echo the `request_id`, set `approve` true/false:\n\n"
    '```json\n'
    '{"to": "team-lead", "message": {"type": "shutdown_response", "request_id": "...", "approve": true}}\n'
    '{"to": "researcher", "message": {"type": "plan_approval_response", "request_id": "...", "approve": false, "feedback": "add error handling"}}\n'
    "```\n\n"
    "Approving shutdown terminates your process. Rejecting plan sends the teammate back to revise. "
    "Don't originate `shutdown_request` unless asked. Don't send structured JSON status messages - use TaskUpdate."
)


# 会话级邮箱:teammate 名 -> 消息队列(P2 in-process;原版用 mailbox 文件 + 跨进程)
_MAILBOXES: dict[str, list[dict]] = {}
# teammate 注册表:agentId/name -> {"name":..., "agent_id":...}
_TEAMMATES: dict[str, dict] = {}


def register_teammate(name: str, agent_id: str | None = None) -> None:
    _TEAMMATES[name] = {"name": name, "agent_id": agent_id or name}
    _MAILBOXES.setdefault(name, [])


def list_teammates() -> list[str]:
    return list(_TEAMMATES.keys())


def drain_mailbox(name: str) -> list[dict]:
    return _MAILBOXES.pop(name, []) if name in _MAILBOXES else []


class SendMessageTool(Tool):
    name = SEND_MESSAGE_TOOL_NAME
    search_hint = "send a message to another agent or teammate"
    max_result_size_chars = 100_000
    input_schema = SendMessageInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Send a message to another agent"

    async def prompt(self) -> str:
        return _PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return False

    def is_concurrency_safe(self, input_: dict) -> bool:
        return False

    def validate_input(self, input_: dict) -> ValidationResult:
        to = (input_ or {}).get("to", "")
        message = (input_ or {}).get("message")
        if not to:
            return ValidationResult.fail("to is required")
        if message is None:
            return ValidationResult.fail("message is required")
        if isinstance(message, str) and not (input_ or {}).get("summary"):
            return ValidationResult.fail("summary is required when message is a string")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        to = args["to"]
        summary = args.get("summary", "")
        message = args["message"]

        # 广播
        if to == "*":
            recipients = [n for n in _TEAMMATES if _TEAMMATES[n].get("agent_id") != getattr(context, "agent_id", None)]
            if not recipients:
                return ToolResult(data="No teammates to broadcast to (you are the only team member).")
            for name in recipients:
                _MAILBOXES.setdefault(name, []).append({
                    "from": getattr(context, "agent_id", None) or "main",
                    "summary": summary, "message": message,
                })
            return ToolResult(data=f"Broadcast sent to {len(recipients)} teammate(s): {', '.join(recipients)}")

        # 定向
        if to not in _TEAMMATES and to != TEAM_LEAD_NAME:
            # 可能是 agentId(后台 agent 任务);尝试 resume
            runner = getattr(context, "agent_runner", None)
            if runner is not None and hasattr(runner, "resume_agent"):
                try:
                    report = await runner.resume_agent(to, message)
                    return ToolResult(data=f"Resumed agent {to}; response: {report}")
                except Exception as e:  # noqa: BLE001
                    return ToolResult(data=f"Could not resume agent {to}: {e}")
            return ToolResult(
                data=f'Unknown recipient "{to}". Known teammates: {", ".join(_TEAMMATES) or "(none)"}. '
                "Use ListPeers to discover available agents."
            )

        _MAILBOXES.setdefault(to, []).append({
            "from": getattr(context, "agent_id", None) or "main",
            "summary": summary, "message": message,
        })

        # 协议消息处理
        if isinstance(message, dict):
            mtype = message.get("type")
            if mtype == "shutdown_response" and message.get("approve"):
                return ToolResult(data="Shutdown approved. Your process will terminate.")
            if mtype == "plan_approval_response":
                approved = message.get("approve")
                return ToolResult(data=f"Plan {'approved' if approved else 'rejected'} response delivered to {to}.")

        return ToolResult(data=f"Message sent to {to}.")
