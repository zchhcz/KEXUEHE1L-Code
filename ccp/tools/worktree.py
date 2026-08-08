"""EnterWorktree / ExitWorktree 工具。对应原版 packages/builtin-tools/src/tools/
EnterWorktreeTool/ + ExitWorktreeTool/。

EnterWorktree:在 .claude/worktrees/ 下创建隔离 git worktree(新分支基于 HEAD),
              切换会话工作目录到 worktree。
ExitWorktree:退出 worktree 会话(keep 保留 / remove 删除),恢复原 cwd。
"""

from __future__ import annotations

import os
import re
import subprocess
import uuid

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import ENTER_WORKTREE_TOOL_NAME, EXIT_WORKTREE_TOOL_NAME

_SLUG_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")


def _validate_slug(name: str) -> str:
    if not name:
        raise ValueError("name must not be empty")
    if len(name) > 64:
        raise ValueError("name must be <= 64 chars")
    if not _SLUG_RE.match(name):
        raise ValueError("name may contain only letters, digits, dots, underscores, dashes, and '/'")
    return name


def _git_root(cwd: str) -> str | None:
    try:
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            return r.stdout.strip() or None
    except Exception:
        pass
    return None


def _git_common_root(cwd: str) -> str:
    """对应原版 findCanonicalGitRoot:解析到主仓库根(从 worktree 内也能定位)。"""
    try:
        r = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=cwd,
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            git_dir = r.stdout.strip()
            # git_dir 可能相对(普通仓库 ".git")或绝对(worktree 内
            # /path/.git/worktrees/<name>)。须基于参数 cwd 解析绝对路径,
            # 不能用 os.path.abspath(git_dir)——它依赖进程 cwd,当进程 cwd
            # 恰好是别的 git 仓库时会误解析到错误仓库根(_git_root 命中进程 cwd
            # 仓库返回非 None,使 _git_root(cwd) 兜底失效)。
            git_dir_abs = git_dir if os.path.isabs(git_dir) else os.path.join(cwd, git_dir)
            git_dir_abs = os.path.normpath(git_dir_abs)
            norm = git_dir_abs.replace(os.sep, "/")
            # /path/to/repo/.git/worktrees/<name> -> 主仓库根
            if "/.git/worktrees/" in norm:
                # .git/worktrees/<name> -> 回退到 .git 的父目录(主仓库根)
                parent = os.path.dirname(os.path.dirname(os.path.dirname(git_dir_abs)))
            else:
                # 普通 .git -> 主仓库根 = .git 的父目录
                parent = os.path.dirname(git_dir_abs)
            root = _git_root(parent) or _git_root(cwd)
            return root or cwd
    except Exception:
        pass
    return cwd


# 会话级 worktree 状态(对应原版 worktreeSession + saveWorktreeState)
_WORKTREE_STATE: dict = {}  # {"worktreePath":..., "worktreeBranch":..., "originalCwd":...}


def _in_worktree_session() -> bool:
    return bool(_WORKTREE_STATE)


# ── EnterWorktree ─────────────────────────────────────────────────────────────
class EnterWorktreeInput(BaseModel):
    name: str | None = Field(None, description="Optional name for the worktree. Each '/'-separated segment may contain only letters, digits, dots, underscores, and dashes; max 64 chars total. A random name is generated if not provided.")


_ENTER_PROMPT = (
    "Use this tool ONLY when the user explicitly asks to work in a worktree. This tool creates an "
    "isolated git worktree and switches the current session into it.\n\n"
    "## When to Use\n\n"
    '- The user explicitly says "worktree" (e.g., "start a worktree", "work in a worktree", "create a worktree", "use a worktree")\n\n'
    "## When NOT to Use\n\n"
    "- The user asks to create a branch, switch branches, or work on a different branch - use git commands instead\n"
    "- The user asks to fix a bug or work on a feature - use normal git workflow unless they specifically mention worktrees\n"
    "- Never use this tool unless the user explicitly mentions \"worktree\"\n\n"
    "## Requirements\n\n"
    "- Must be in a git repository, OR have WorktreeCreate/WorktreeRemove hooks configured in settings.json\n"
    "- Must not already be in a worktree\n\n"
    "## Behavior\n\n"
    "- In a git repository: creates a new git worktree inside `.claude/worktrees/` with a new branch based on HEAD\n"
    "- Outside a git repository: delegates to WorktreeCreate/WorktreeRemove hooks for VCS-agnostic isolation\n"
    "- Switches the session's working directory to the new worktree\n"
    "- Use ExitWorktree to leave the worktree mid-session (keep or remove). On session exit, if still in the worktree, the user will be prompted to keep or remove it\n\n"
    "## Parameters\n\n"
    "- `name` (optional): A name for the worktree. If not provided, a random name is generated.\n"
)


class EnterWorktreeTool(Tool):
    name = ENTER_WORKTREE_TOOL_NAME
    search_hint = "create an isolated git worktree and switch into it"
    max_result_size_chars = 100_000
    input_schema = EnterWorktreeInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Creates an isolated git worktree and switches the session into it"

    async def prompt(self) -> str:
        return _ENTER_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return False

    def is_enabled(self) -> bool:
        # 对应原版 isWorktreeModeEnabled(默认开;env KEXUEHE1L_DISABLE_WORKTREE 关闭)
        return os.environ.get("KEXUEHE1L_DISABLE_WORKTREE", "").lower() not in ("1", "true", "yes", "on")

    def validate_input(self, input_: dict) -> ValidationResult:
        name = (input_ or {}).get("name")
        if name:
            try:
                _validate_slug(name)
            except ValueError as e:
                return ValidationResult.fail(str(e))
        if _in_worktree_session():
            return ValidationResult.fail("Already in a worktree session")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        cwd = getattr(context, "cwd", None) or os.getcwd()
        root = _git_common_root(cwd)
        if _git_root(root) is None:
            return ToolResult(data="Not in a git repository. EnterWorktree requires a git repo (or WorktreeCreate hooks).")

        name = args.get("name") or uuid.uuid4().hex[:8]
        try:
            _validate_slug(name)
        except ValueError as e:
            return ToolResult(data=f"Invalid worktree name: {e}")

        wt_path = os.path.join(root, ".claude", "worktrees", name)
        branch = f"cc-worktree-{name}"

        # git worktree add -b <branch> <path> HEAD
        try:
            os.makedirs(os.path.dirname(wt_path), exist_ok=True)
            r = subprocess.run(
                ["git", "worktree", "add", "-b", branch, wt_path, "HEAD"],
                cwd=root, capture_output=True, text=True, timeout=120,
            )
        except FileNotFoundError:
            return ToolResult(data="git not found; cannot create worktree.")
        if r.returncode != 0:
            return ToolResult(data=f"git worktree add failed: {r.stderr.strip() or r.stdout.strip()}")

        # 切换会话 cwd
        _WORKTREE_STATE.clear()
        _WORKTREE_STATE.update(worktreePath=wt_path, worktreeBranch=branch, originalCwd=cwd)
        if hasattr(context, "cwd"):
            context.cwd = wt_path

        branch_info = f" on branch {branch}"
        return ToolResult(
            data=f"Created worktree at {wt_path}{branch_info}. The session is now working in the worktree. "
            "Use ExitWorktree to leave mid-session, or exit the session to be prompted."
        )


# ── ExitWorktree ──────────────────────────────────────────────────────────────
class ExitWorktreeInput(BaseModel):
    action: str = Field(..., description='"keep" leaves the worktree and branch on disk; "remove" deletes both.')
    discard_changes: bool | None = Field(False, description='Required true when action is "remove" and the worktree has uncommitted files or unmerged commits. The tool will refuse and list them otherwise.')


_EXIT_PROMPT = (
    "Exit a worktree session created by EnterWorktree and return the session to the original working directory.\n\n"
    "## Scope\n\n"
    "This tool ONLY operates on worktrees created by EnterWorktree in this session. It will NOT touch:\n"
    "- Worktrees you created manually with `git worktree add`\n"
    "- Worktrees from a previous session (even if created by EnterWorktree then)\n"
    "- The directory you're in if EnterWorktree was never called\n\n"
    "If called outside an EnterWorktree session, the tool is a **no-op**: it reports that no worktree session is active and takes no action. Filesystem state is unchanged.\n\n"
    "## When to Use\n\n"
    '- The user explicitly asks to "exit the worktree", "leave the worktree", "go back", or otherwise end the worktree session\n'
    "- Do NOT call this proactively - only when the user asks\n\n"
    "## Parameters\n\n"
    '- `action` (required): `"keep"` or `"remove"`\n'
    '  - `"keep"` - leave the worktree directory and branch intact on disk. Use this if the user wants to come back to the work later, or if there are changes to preserve.\n'
    '  - `"remove"` - delete the worktree directory and its branch. Use this for a clean exit when the work is done or abandoned.\n'
    '- `discard_changes` (optional, default false): only meaningful with `action: "remove"`. If the worktree has uncommitted files or commits not on the original branch, the tool will REFUSE to remove it unless this is set to `true`.\n\n'
    "## Behavior\n\n"
    "- Restores the session's working directory to where it was before EnterWorktree\n"
    "- Clears CWD-dependent caches (system prompt sections, memory files, plans directory)\n"
    "- Once exited, EnterWorktree can be called again to create a fresh worktree\n"
)


class ExitWorktreeTool(Tool):
    name = EXIT_WORKTREE_TOOL_NAME
    search_hint = "exit a worktree session and restore original cwd"
    max_result_size_chars = 100_000
    input_schema = ExitWorktreeInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Exit a worktree session, returning the session to its original working directory"

    async def prompt(self) -> str:
        return _EXIT_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return False

    def is_enabled(self) -> bool:
        return os.environ.get("KEXUEHE1L_DISABLE_WORKTREE", "").lower() not in ("1", "true", "yes", "on")

    def validate_input(self, input_: dict) -> ValidationResult:
        action = (input_ or {}).get("action")
        if action not in ("keep", "remove"):
            return ValidationResult.fail('action must be "keep" or "remove"')
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        if not _in_worktree_session():
            return ToolResult(data="No worktree session is active. (no-op)")

        action = args["action"]
        discard = args.get("discard_changes", False)
        wt_path = _WORKTREE_STATE.get("worktreePath", "")
        branch = _WORKTREE_STATE.get("worktreeBranch", "")
        original_cwd = _WORKTREE_STATE.get("originalCwd", os.getcwd())

        if action == "remove":
            # 检查未提交改动
            has_changes = _worktree_has_uncommitted(wt_path)
            unmerged = _worktree_has_unmerged_commits(wt_path, branch)
            if (has_changes or unmerged) and not discard:
                parts = []
                if has_changes:
                    parts.append("uncommitted files")
                if unmerged:
                    parts.append("commits not on the original branch")
                return ToolResult(
                    data=f"Refusing to remove worktree with {' and '.join(parts)}. "
                    "Confirm with the user before re-invoking with discard_changes: true."
                )
            # git worktree remove --force
            subprocess.run(["git", "worktree", "remove", "--force", wt_path],
                            cwd=original_cwd, capture_output=True, text=True, timeout=60)
            if branch:
                subprocess.run(["git", "branch", "-D", branch],
                                cwd=original_cwd, capture_output=True, text=True, timeout=30)

        # 恢复 cwd
        if hasattr(context, "cwd"):
            context.cwd = original_cwd
        _WORKTREE_STATE.clear()
        msg = "Left the worktree. " + ("Worktree directory and branch removed." if action == "remove" else "Worktree left intact on disk.")
        return ToolResult(data=msg)


def _worktree_has_uncommitted(wt_path: str) -> bool:
    try:
        r = subprocess.run(["git", "status", "--porcelain"], cwd=wt_path,
                           capture_output=True, text=True, timeout=30)
        return bool(r.stdout.strip())
    except Exception:
        return False


def _worktree_has_unmerged_commits(wt_path: str, branch: str) -> bool:
    if not branch:
        return False
    try:
        # 分支相对 HEAD 有多少提交
        r = subprocess.run(["git", "rev-list", "--count", f"HEAD..{branch}"],
                           cwd=wt_path, capture_output=True, text=True, timeout=30)
        return int(r.stdout.strip() or "0") > 0
    except Exception:
        return False
