"""Command 基类与类型。对应原版 src/types/command.ts。

三类命令(原版 prompt / local / local-jsx):
- PromptCommand: 把 prompt 注入对话(由 LLM 处理)
- LocalCommand: 本地执行,返回 text/compact/skip
- (local-jsx 在 Python 端并入 LocalCommand,UI 由 REPL 渲染)
"""

from __future__ import annotations

from typing import Any, Callable, Literal, Union

LocalCommandResultType = Literal["text", "compact", "skip"]


class LocalCommandResult:
    """对应原版 LocalCommandResult。"""

    def __init__(self, type: LocalCommandResultType = "text", value: str = "", messages: list | None = None):
        self.type = type
        self.value = value
        self.messages = messages or []
        # goal 驱动:/goal set|resume|continue 后,REPL 启动 goal 续轮循环
        self.should_goal_query: bool = False


class Command:
    """对应原版 CommandBase。"""

    def __init__(self):
        self.name: str = ""
        self.description: str = ""
        self.aliases: list[str] = []
        self.is_hidden: bool = False
        self.argument_hint: str | None = None
        self.when_to_use: str | None = None
        self.user_invocable: bool = True
        self.immediate: bool = False
        self.is_sensitive: bool = False
        self.disable_model_invocation: bool = False
        self.loaded_from: str = "builtin"

    def is_enabled(self) -> bool:
        return True

    def user_facing_name(self) -> str:
        return self.name

    def has_user_specified_description(self) -> bool:
        return False


class PromptCommand(Command):
    """对应原版 PromptCommand。注入 prompt 到对话。"""

    def __init__(self, name: str, description: str, prompt: Union[str, Callable[..., Any]], **kwargs):
        super().__init__()
        self.name = name
        self.description = description
        self.prompt = prompt
        # 可覆盖系统提示/模型
        self.arg_names: list[str] = kwargs.pop("arg_names", [])
        self.system_prompt: str | None = kwargs.pop("system_prompt", None)
        self.append_system_prompt: str | None = kwargs.pop("append_system_prompt", None)
        self.model: str | None = kwargs.pop("model", None)
        # 其余通用字段
        self.aliases = kwargs.pop("aliases", [])
        self.argument_hint = kwargs.pop("argument_hint", None)
        self.is_hidden = kwargs.pop("is_hidden", False)
        for k, v in kwargs.items():
            setattr(self, k, v)

    def resolve_prompt(self, args: str = "", context: Any = None) -> str:
        if callable(self.prompt):
            return self.prompt(args, context)
        return self.prompt


class LocalCommand(Command):
    """对应原版 LocalCommand。本地执行,返回 LocalCommandResult。"""

    def __init__(self, name: str, description: str, call: Callable[..., Any], **kwargs):
        super().__init__()
        self.name = name
        self.description = description
        self.call = call
        self.aliases = kwargs.pop("aliases", [])
        self.argument_hint = kwargs.pop("argument_hint", None)
        self.is_hidden = kwargs.pop("is_hidden", False)
        self.immediate = kwargs.pop("immediate", False)
        for k, v in kwargs.items():
            setattr(self, k, v)


def get_command_name(cmd: Command) -> str:
    """对应原版 getCommandName。"""
    return cmd.user_facing_name() or cmd.name


def is_command_enabled(cmd: Command) -> bool:
    """对应原版 isCommandEnabled。"""
    return cmd.is_enabled()
