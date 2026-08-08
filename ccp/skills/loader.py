"""Skills 系统。对应原版 src/skills/ + packages/builtin-tools/.../SkillTool。

SKILL.md 格式(YAML frontmatter + markdown body):
  ---
  name: commit
  description: Create a git commit
  when_to_use: When the user asks to commit
  allowed-tools: Bash, Read, Edit
  model: inherit      # haiku/sonnet/opus/inherit/具体 ID
  argument-hint: "[message]"
  user-invocable: "true"
  ---
  # Skill body(注入对话的指令)

5 个来源:builtin commands / bundled / disk / MCP / legacy。P2 实现
disk + bundled + commands(slash 命令中 type=prompt 的视为 skill)。

两种执行路径:inline(把 body 注入主对话 prompt)/ fork(派生子 agent 执行)。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

# ── Skill 数据结构 ────────────────────────────────────────────────────────────
@dataclass
class Skill:
    name: str
    description: str = ""
    when_to_use: str | None = None
    allowed_tools: list[str] = field(default_factory=list)
    model: str | None = None
    argument_hint: str | None = None
    user_invocable: bool = False
    source: str = "disk"  # disk | bundled | command | mcp | legacy
    body: str = ""  # markdown 指令正文
    path: str | None = None  # 磁盘来源路径
    plugin_info: dict | None = None

    def to_listing_line(self) -> str:
        """System-reminder 列表行(对应原版 listing 格式)。"""
        desc = self.description
        if self.when_to_use:
            desc = f"{self.description} - {self.when_to_use}" if self.description else self.when_to_use
        if len(desc) > 200:
            desc = desc[:199] + "…"
        hint = f" {self.argument_hint}" if self.argument_hint else ""
        return f"- /{self.name}{hint} - {desc}"


# ── frontmatter 解析  (对应原版 frontmatterParser)────────────────────────────
_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)


def parse_skill_md(content: str, name_fallback: str = "") -> Skill:
    """解析 SKILL.md:frontmatter(YAML 子集)+ body。"""
    frontmatter: dict = {}
    body = content
    m = _FM_RE.match(content)
    if m:
        frontmatter = _parse_simple_yaml(m.group(1))
        body = m.group(2).strip()
    # 取 name(优先 frontmatter,fallback 文件名)
    name = frontmatter.get("name") or name_fallback
    allowed = frontmatter.get("allowed-tools")
    if isinstance(allowed, str):
        allowed = [a.strip() for a in allowed.split(",") if a.strip()]
    elif allowed is None:
        allowed = []
    return Skill(
        name=name,
        description=frontmatter.get("description", "") or "",
        when_to_use=frontmatter.get("when_to_use"),
        allowed_tools=list(allowed),
        model=frontmatter.get("model"),
        argument_hint=frontmatter.get("argument-hint"),
        user_invocable=_truthy(frontmatter.get("user-invocable")),
        source="disk",
        body=body,
    )


def _parse_simple_yaml(text: str) -> dict:
    """轻量 YAML 子集解析(key: value,列表用逗号或 - 项)。
    不依赖 PyYAML,避免引入额外依赖。对应原版 parseYaml 的子集。
    """
    out: dict = {}
    for line in text.splitlines():
        line = line.rstrip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("- "):
            continue  # 列表项暂不支持(用逗号形式)
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        k = k.strip()
        v = v.strip()
        if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
            v = v[1:-1]
        if v == "":
            out[k] = None
        else:
            out[k] = v
    return out


def _truthy(v) -> bool:
    if v is None:
        return False
    return str(v).lower() in ("true", "1", "yes", "on")


# ── 磁盘加载  (对应原版 loadSkillsDir)──────────────────────────────────────
def _skills_dirs(cwd: str) -> list[str]:
    """skill 搜索目录:项目 .claude/skills/ + 用户 ~/.claude/skills/。"""
    home = os.path.expanduser("~")
    return [
        os.path.join(cwd, ".claude", "skills"),
        os.path.join(home, ".claude", "skills"),
    ]


def load_skills_from_disk(cwd: str) -> list[Skill]:
    """从磁盘加载所有 SKILL.md。每个子目录或 .md 文件是一个 skill。"""
    skills: list[Skill] = []
    seen_names: set[str] = set()
    for d in _skills_dirs(cwd):
        if not os.path.isdir(d):
            continue
        for entry in sorted(os.listdir(d)):
            entry_path = os.path.join(d, entry)
            skill = None
            if os.path.isdir(entry_path):
                md = os.path.join(entry_path, "SKILL.md")
                if os.path.isfile(md):
                    try:
                        with open(md, "r", encoding="utf-8") as f:
                            skill = parse_skill_md(f.read(), name_fallback=entry)
                        skill.path = md
                    except Exception:
                        continue
            elif entry.lower().endswith(".md"):
                try:
                    with open(entry_path, "r", encoding="utf-8") as f:
                        skill = parse_skill_md(f.read(), name_fallback=entry[:-3])
                    skill.path = entry_path
                except Exception:
                    continue
            if skill is not None and skill.name and skill.name not in seen_names:
                seen_names.add(skill.name)
                skills.append(skill)
    return skills


# ── bundled skills  (对应原版 src/skills/bundled/ 的硬编码子集)──────────────
def _bundled_skills() -> list[Skill]:
    """内置 bundled skill。对应原版 src/skills/bundled/index.ts。"""
    return [
        Skill(
            name="verify", description="Verify changes across dimensions, verify each finding",
            when_to_use="After making changes that should be reviewed",
            allowed_tools=["Read", "Grep", "Glob", "Bash"],
            source="bundled",
            body=(
                "Review the changed files across dimensions (correctness, security, efficiency, "
                "test coverage). For each finding, adversarially verify it is real before reporting. "
                "Report verified findings ranked most-severe first."
            ),
        ),
        Skill(
            name="debug", description="Systematically debug an issue",
            when_to_use="When diagnosing a bug or unexpected behavior",
            allowed_tools=["Read", "Grep", "Glob", "Bash"],
            source="bundled",
            body=(
                "Reproduce the issue, isolate the root cause by reading the relevant code and logs, "
                "form a hypothesis, test it with a focused change or probe, and confirm the fix resolves "
                "the reproduction. Do not paper over the symptom."
            ),
        ),
    ]


# ── 命令派生的 skill  (对应原版 getSlashCommandToolSkills)───────────────────
def load_command_skills() -> list[Skill]:
    """把已注册的 PromptCommand 视为 skill。"""
    from ccp.commands.registry import get_commands

    skills: list[Skill] = []
    for cmd in get_commands():
        if getattr(cmd, "type", None) != "prompt" and not hasattr(cmd, "resolve_prompt"):
            continue
        if getattr(cmd, "disable_model_invocation", False):
            continue
        skills.append(Skill(
            name=cmd.name, description=cmd.description,
            when_to_use=getattr(cmd, "when_to_use", None),
            argument_hint=cmd.argument_hint, user_invocable=True,
            source="command", body="",
        ))
    return skills


# ── 注册表  ──────────────────────────────────────────────────────────────────
_REGISTRY: dict[str, Skill] = {}
_CWD_KEY: str | None = None


def load_all_skills(cwd: str) -> list[Skill]:
    """加载全部 skill(disk + bundled + command),注册并返回。"""
    global _CWD_KEY
    # cwd 变化才重新加载 disk skills
    skills: list[Skill] = []
    skills.extend(_bundled_skills())
    skills.extend(load_skills_from_disk(cwd))
    skills.extend(load_command_skills())
    _REGISTRY.clear()
    for s in skills:
        # C8 修复:extend 顺序为 bundled->disk->command,first-wins(_REGISTRY 未占用才注册)
        # 故实际优先级为 bundled > disk > command(原注释 "disk > bundled > command" 写反)
        if s.name not in _REGISTRY:
            _REGISTRY[s.name] = s
    _CWD_KEY = cwd
    return list(_REGISTRY.values())


def get_skill(name: str) -> Skill | None:
    return _REGISTRY.get(name)


def list_skills() -> list[Skill]:
    return list(_REGISTRY.values())


def format_skill_listing(skills: list[Skill], char_budget: int = 8000) -> str:
    """格式化 skill 列表注入 system-reminder。对应原版 getPrompt 的 listing。"""
    if not skills:
        return "No skills available."
    lines = ["Available skills:", ""]
    total = 0
    for s in skills:
        line = s.to_listing_line()
        if total + len(line) > char_budget:
            break
        lines.append(line)
        total += len(line)
    return "\n".join(lines)
