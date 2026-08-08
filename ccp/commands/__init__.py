"""ccp.commands 子包。斜杠命令,对应原版 src/commands.ts + src/types/command.ts。"""

from ccp.commands.base import (
    Command,
    LocalCommand,
    PromptCommand,
    LocalCommandResult,
    get_command_name,
    is_command_enabled,
)
from ccp.commands.registry import (
    get_command,
    get_commands,
    is_slash_command,
    register_command,
    register_builtins,
)

__all__ = [
    "Command",
    "LocalCommand",
    "PromptCommand",
    "LocalCommandResult",
    "get_command_name",
    "is_command_enabled",
    "get_command",
    "get_commands",
    "is_slash_command",
    "register_command",
    "register_builtins",
]
