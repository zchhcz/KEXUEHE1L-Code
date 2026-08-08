"""脚本解析与执行。对应原版 packages/workflow-engine/src/script.ts (parseScript)。

Python 脚本约定(原版是 JS async function body,这里改为 Python 模块):
- 模块级 `meta = {"name": ..., "description": ..., "phases": [...]}`(纯字面量,
  ast.literal_eval 强制;原版用 new Function('return (...)') 做同等校验)
- 定义 `async def main():` 返回结果(对应原版顶层 `return`),引擎 `await main()`
- 原语 agent/parallel/pipeline/phase/log/workflow/args/budget 作为全局名注入,
  main() 内可直接调用(函数 __globals__ 指向注入的 namespace)
- 禁止 import / from...import(对应原版禁止 ESM import)
- 禁止非确定性调用:time.time/time.monotonic/time.perf_counter/random.*/datetime.now()/
  datetime.today()/uuid.uuid4/uuid.uuid1(对应原版 Date.now()/Math.random() 沙箱)
- 同脚本+同 args+同调用顺序 -> journal 100% 命中
"""

from __future__ import annotations

import ast
import builtins as _builtins
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ccp.services.workflow.types import (
    NonDeterministicError,
    ScriptError,
    WorkflowMeta,
)

# P5-9:工作流脚本沙箱禁用的内置(可逃逸/执行任意代码/IO)
_FORBIDDEN_BUILTINS = {
    "__import__", "eval", "exec", "compile", "open", "globals", "locals",
    "vars", "breakpoint", "input", "exit", "quit", "help",
}


def _safe_builtins() -> dict[str, Any]:
    """受限 builtins:保留常规(len/range/print/...),移除可逃逸/IO 的内置。"""
    return {k: v for k, v in vars(_builtins).items() if k not in _FORBIDDEN_BUILTINS}


# 非确定性 time.* 函数
_FORBIDDEN_TIME = {
    "time", "monotonic", "perf_counter", "time_ns", "monotonic_ns", "perf_counter_ns",
    "process_time", "thread_time",
}
# datetime 类上的非确定性方法(无参调用)
_FORBIDDEN_DATETIME_METHODS = {"now", "today", "utcnow", "utcfromtimestamp"}
# uuid 非确定性函数
_FORBIDDEN_UUID = {"uuid4", "uuid1"}


@dataclass
class ParsedScript:
    meta: WorkflowMeta | None
    execute: Callable[[Any, Any, Any], Awaitable[Any]]
    source: str

    @property
    def name(self) -> str:
        return self.meta.name if self.meta else "workflow"


def parse_script(source: str) -> ParsedScript:
    """解析脚本:提 meta + 静态校验 + 编译。返回 ParsedScript(execute 闭包)。"""
    if not source or not source.strip():
        raise ScriptError("script is empty")

    # 1. AST 解析(语法错误在此抛)
    try:
        tree = ast.parse(source, filename="<workflow>", mode="exec")
    except SyntaxError as e:
        raise ScriptError(f"Script syntax error: {e.msg} (line {e.lineno})") from None

    # 2. 提 meta(模块级 `meta = {...}` 纯字面量)
    meta = _extract_meta(tree)

    # 3. 静态校验:禁用 import + 非确定性调用
    _assert_script_body(tree)

    # 4. 必须定义 async def main()(Python 约定;原版顶层 return)
    if not _has_async_main(tree):
        raise ScriptError(
            "script must define `async def main():` returning the workflow result"
        )

    # 4. 编译
    try:
        code = compile(tree, "<workflow>", "exec")
    except SyntaxError as e:  # 极少见(ast 已通过),兜底
        raise ScriptError(f"Script compile error: {e.msg}") from None

    def execute(hooks: Any, args: Any, budget: Any) -> Awaitable[Any]:
        """在注入原语的 namespace 中 exec 脚本,然后 await main()。"""
        ns: dict[str, Any] = {
            "__name__": "__workflow__",
            # P5-9 修复:原 __builtins__ 暴露全部内置 -> __import__('os').system(...)
            # / eval(...) 等可绕过沙箱。改用受限 builtins(移除 __import__/eval/
            # exec/compile/open/globals/locals/vars 等)
            "__builtins__": _safe_builtins(),
            # 原语(由 makeHooks 提供)
            "agent": hooks.agent,
            "parallel": hooks.parallel,
            "pipeline": hooks.pipeline,
            "phase": hooks.phase,
            "log": hooks.log,
            "workflow": hooks.workflow,
            # 全局值
            "args": args,
            "budget": budget,
            # meta 也暴露(脚本可读自己的 meta)
            "meta": meta,
        }
        try:
            exec(code, ns)  # noqa: S102 - 沙箱化执行用户脚本
        except NonDeterministicError:
            raise
        except WorkflowMeta:  # 不会到这
            raise
        except Exception as e:
            raise ScriptError(f"Script top-level error: {e}") from None
        main = ns.get("main")
        if main is None:
            raise ScriptError(
                "script must define `async def main():` returning the workflow result"
            )
        if not callable(main):
            raise ScriptError("`main` must be an async function")
        import asyncio

        coro = main()
        if not asyncio.iscoroutine(coro):
            raise ScriptError("`main()` must return a coroutine (use `async def main`)")
        return coro

    return ParsedScript(meta=meta, execute=execute, source=source)


def _has_async_main(tree: ast.Module) -> bool:
    """脚本是否定义了模块级 `async def main()`。"""
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "main":
            return True
    return False


def _extract_meta(tree: ast.Module) -> WorkflowMeta | None:
    """提取模块级 `meta = {...}`(纯字面量)。对应原版 extractMeta + validateMeta。"""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "meta":
                    try:
                        value = ast.literal_eval(node.value)
                    except (ValueError, SyntaxError) as e:
                        raise ScriptError(
                            "meta must be a plain literal (no variable references, "
                            f"function calls, or spreads): {e}"
                        ) from None
                    return WorkflowMeta.from_dict(value)
        elif isinstance(node, ast.AnnAssign):
            t = node.target
            if isinstance(t, ast.Name) and t.id == "meta" and node.value is not None:
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, SyntaxError) as e:
                    raise ScriptError(
                        f"meta must be a plain literal: {e}"
                    ) from None
                return WorkflowMeta.from_dict(value)
    return None


def _assert_script_body(tree: ast.Module) -> None:
    """静态扫描:禁止 import + 非确定性调用。对应原版 assertScriptBody + Date/Math 沙箱。"""
    for node in ast.walk(tree):
        # 禁止 import(对应原版禁止 ESM import / dynamic import)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise ScriptError(
                "import statements are not allowed in workflow scripts "
                "(primitives agent/parallel/pipeline/phase/log/workflow/args/budget "
                "are injected as globals)"
            )
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # P5-9 防御深度:直接调用 __import__/eval/exec/compile/open 等禁用内置
        if isinstance(func, ast.Name) and func.id in _FORBIDDEN_BUILTINS:
            raise ScriptError(
                f"{func.id}() is not allowed in workflow scripts "
                "(sandboxed execution; primitives are injected as globals)"
            )
        # time.time() / time.monotonic() ...
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            mod, attr = func.value.id, func.attr
            if mod == "time" and attr in _FORBIDDEN_TIME:
                raise NonDeterministicError(
                    f"time.{attr}() is not available in workflow scripts "
                    "(would break resume determinism); pass timestamps via args"
                )
            if mod == "random":
                raise NonDeterministicError(
                    f"random.{attr}() is not available in workflow scripts "
                    "(would break resume determinism); vary by index instead"
                )
            if mod == "uuid" and attr in _FORBIDDEN_UUID:
                raise NonDeterministicError(
                    f"uuid.{attr}() is not available in workflow scripts; "
                    "derive identifiers from args or index instead"
                )
            if mod in ("datetime",) and attr in _FORBIDDEN_DATETIME_METHODS:
                raise NonDeterministicError(
                    f"datetime.{attr}() is not available in workflow scripts; "
                    "pass timestamps via args"
                )
        # datetime.datetime.now() / datetime.date.today()(嵌套属性)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Attribute):
            inner = func.value
            if (
                isinstance(inner.value, ast.Name)
                and inner.value.id in ("datetime", "date")
                and func.attr in _FORBIDDEN_DATETIME_METHODS
            ):
                raise NonDeterministicError(
                    f"{inner.value.id}.{inner.attr}.{func.attr}() is not available "
                    "in workflow scripts; pass timestamps via args"
                )


def sanitize_workflow_name(name: str) -> str:
    """对应原版 sanitizeWorkflowName:拒绝路径分隔符/null 字节/./.. 。"""
    if not name:
        raise ScriptError("workflow name must not be empty")
    import re

    if "\x00" in name:
        raise ScriptError("workflow name must not contain null bytes")
    if name in (".", ".."):
        raise ScriptError("workflow name must not be '.' or '..'")
    if re.search(r"[\\/]", name):
        raise ScriptError("workflow name must not contain path separators")
    return name
