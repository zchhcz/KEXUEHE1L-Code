# CCP 使用说明

> `ccp`(kexuehe1l-code-python)是 Python 实现的交互式 AI 编码助手 CLI，灵感源自 Claude Code，运行在终端(TUI)中。
> 本文是面向**使用者**的完整手册。项目架构与特性总览见 [README.md](README.md)。

## 目录

- [一、安装与环境](#一安装与环境)
- [二、配置鉴权](#二配置鉴权)
- [三、三种运行方式](#三三种运行方式)
- [四、REPL 交互操作](#四repl-交互操作)
- [五、斜杠命令](#五斜杠命令)
- [六、工具清单](#六工具清单)
- [七、权限模型](#七权限模型)
- [八、会话持久化与恢复](#八会话持久化与恢复)
- [九、CLAUDE.md 项目记忆](#九claudemd-项目记忆)
- [十、MCP 外部工具接入](#十mcp-外部工具接入)
- [十一、Hooks 钩子](#十一hooks-钩子)
- [十二、压缩与上下文管理](#十二压缩与上下文管理)
- [十三、成本追踪](#十三成本追踪)
- [十四、测试与开发](#十四测试与开发)
- [十五、常见问题排查](#十五常见问题排查)
- [附录:环境变量速查表](#附录环境变量速查表)

---

## 一、安装与环境

### 环境要求

- **Python ≥ 3.10**(推荐 3.10 / 3.11 / 3.12;3.14 已验证可跑但部分第三方库轮子滞后)
- 操作系统:Windows / macOS / Linux 均可

### 安装步骤

```bash
cd KEXUEHE1L-Code

# 方式 A:可编辑安装(推荐,注册 ccp 命令到 PATH)
pip install -e .

# 方式 B:只装依赖,用 python -m ccp 调用
pip install -r requirements.txt
```

> 推荐用 conda 隔离环境:
> ```bash
> conda create -n ccp python=3.10
> conda activate ccp
> pip install -r requirements.txt
> ```

### 安装后冒烟测试

```bash
python -m ccp --version              # 应输出版本号(零模块加载快速路径)
python -m ccp -p "say hi"            # 一次性查询,验证 API 链路通
python -m ccp /doctor                # 环境诊断(实际是 REPL 命令,见下)
```

`/doctor`(REPL 内)或诊断输出会列出:登录状态、当前 Provider、Python 版本、平台、核心依赖(httpx/rich/prompt_toolkit/pydantic/anyio)是否就绪。

### 可选扩展依赖

核心只依赖 5 个包(httpx/rich/prompt_toolkit/pydantic/anyio)。以下按需安装:

| 功能 | 依赖 | 安装 |
|------|------|------|
| 精确 token 计数 | `tiktoken` | `pip install tiktoken` |
| Voice 语音输入(ASR) | `sounddevice` `numpy` | pip 失败改 `conda install -c conda-forge sounddevice numpy` |
| ComputerUse(屏幕截图/鼠标) | `mss` `pyautogui` | `pip install mss pyautogui` |
| ChromeUse(浏览器自动化) | `playwright` | `pip install playwright && playwright install chromium` |
| 可观测性(Langfuse/Sentry) | `langfuse` `sentry-sdk` | `pip install langfuse sentry-sdk` |

---

## 二、配置鉴权

### 三种配置方式(任选其一)

#### 方式 1:环境变量(直连 Anthropic 或第三方兼容服务)

```bash
export KEXUEHE1L_API_KEY=sk-xxx
# 可选:第三方兼容服务(如自建网关、中转)填其地址
export KEXUEHE1L_BASE_URL=https://your-compatible-endpoint.com
# 可选:Bearer token(优先于 api key)
export KEXUEHE1L_AUTH_TOKEN=...
# 可选:默认模型
export KEXUEHE1L_MODEL=claude-sonnet-5
```

#### 方式 2:REPL 内 `/login` 交互配置

进入 REPL 后输入 `/login`,按提示选择 Provider(Anthropic Compatible)并填入 API key/base_url,凭证存到 `~/.claude/.credentials.json`(本地加密)。`/logout` 清除。

#### 方式 3:配置文件 `settings.json`

编辑 `~/.claude/settings.json`(用户级)或项目 `.claude/settings.json`(项目级):

```json
{
  "env": {
    "KEXUEHE1L_API_KEY": "sk-xxx",
    "KEXUEHE1L_BASE_URL": "https://api.anthropic.com"
  }
}
```

### 切换到第三方模型(7 Provider 适配层)

置 `KEXUEHE1L_USE_<PROVIDER>=1` 即切换适配层,所有 provider 统一以 Anthropic 事件格式工作,上层循环零改动。详见 [README.md](README.md#7-provider-切换p3) 的 Provider 表。

例如接 OpenAI 兼容服务:

```bash
export KEXUEHE1L_USE_OPENAI=1
export OPENAI_API_KEY=sk-xxx
export OPENAI_BASE_URL=https://api.openai.com/v1
export OPENAI_MODEL=gpt-4o
python -m ccp
```

---

## 三、三种运行方式

### 1. 交互式 REPL(默认,最完整)

```bash
python -m ccp
# 或指定工作目录
python -m ccp --cwd /path/to/project
```

进入后是 Rich 渲染的富文本终端界面:模型气泡、流式输出、Markdown 语法高亮、工具调用展开、权限确认菜单、TodoWrite 待办勾选等。退出用 `/exit` 或 `Ctrl+C` 两次 / `Ctrl+D`。

### 2. 非交互一次性查询(`-p` / `--print`)

```bash
python -m ccp -p "列出当前目录文件并解释作用"
python -m ccp -p "修复 auth.py 里的 bug" --output-format json   # 机器可读输出
python -m ccp -p "..." --max-turns 10                           # 限制轮次
```

适合脚本管道、CI、自动化。非交互环境权限默认 auto-allow(可被 deny 规则覆盖)。

### 3. Daemon 模式(常驻 TCP 服务器)

```bash
python -m ccp --daemon                 # 默认 host/port
python -m ccp --daemon --daemon-host 127.0.0.1 --daemon-port 7432
```

以 NDJSON 协议的常驻 TCP 服务器运行,避免每次冷启动,适合被外部程序调用。客户端连接后按行发 JSON 请求,按行收 JSON 响应。

---

## 四、REPL 交互操作

### 输入

- 输入框支持多行编辑(回车发送,`Shift+Enter` 或继续输入换行)、光标移动、复制粘贴
- `↑` / `↓` 翻阅历史输入
- 输入 `/` 触发斜杠命令自动补全(WordCompleter)

### 快捷键

| 按键 | 作用 |
|------|------|
| `Ctrl+C` | 中断当前正在跑的查询(可继续输入下一条);连按退出 |
| `Ctrl+D` | 退出 REPL(EOF) |
| `Shift+Tab` | 循环切换权限模式(default -> acceptEdits -> plan -> bypassPermissions) |
| `Ctrl+O` | 切换 thinking 折叠 / 展开 |
| `/exit` 或 `/quit` | 退出 REPL |

> 注:`Ctrl+C` 中断是**软中断**——停止模型生成,但保留已产出内容,不退出程序。

### 提示符状态徽标

输入框提示符会显示当前激活的开关(未激活不显示),便于一眼看清当前状态:

```
accept-edits thinking >
└──①──────────┘ └──②──┘
```

- **① 权限模式徽标**(彩色):`accept-edits`(绿)/ `plan`(青)/ `bypass`(红);`default` 模式不显示
- **② thinking 徽标**(青):出现表示 thinking 已展开显示完整内容;不出现表示折叠

两个开关相互独立,可任意组合,例如 `bypass thinking >`。

### 权限确认

工具执行写操作(Bash 命令、Write/Edit 等)前会弹权限确认:

```
? Allow Bash: rm temp.log  (1) Yes  (2) Yes, don't ask again  (3) No
```

- `Yes` / `No` —— 本次决定
- `Yes, don't ask again` —— 写入 allow 规则,后续同类免问(见[权限模型](#七权限模型))

### Thinking 折叠 / 展开

模型思考内容(thinking)默认折叠成一行标签,不占空间:

```
∴ Thinking (ctrl+o to expand)
```

- 按 `Ctrl+O` 展开后,后续 thinking 显示完整内容(dim 斜体):

```
∴ Thinking…
    完整思考内容……
```

- 再按 `Ctrl+O` 折回。提示符出现 `thinking` 徽标表示当前为展开态
- 也可用斜杠命令:`/thinking`(切换)、`/thinking on`、`/thinking off`(终端不识别 `Ctrl+O` 时兜底)

> **限制**:终端是只追加的,Ctrl+O 切换影响**后续** thinking 的渲染形态;历史已打印的 thinking 维持切换时的样子,无法回看。要完整回看历史思考,用会话 transcript(`--resume` 或 `/export`)。
> **非交互模式**(`-p` / `--print`):thinking 默认展开显示完整内容,不显示折叠提示(无法交互展开)。

---

## 五、斜杠命令

REPL 内输入 `/命令`。完整命令列表 `/help` 查看。共 50 个(13 本地 + 37 prompt/扩展),分两类:

### 本地命令(立即执行,不调模型)

| 命令 | 作用 |
|------|------|
| `/help` | 显示所有命令与用法 |
| `/clear` | 清空对话历史,释放上下文 |
| `/compact` | 压缩对话(保留摘要进上下文) |
| `/cost` | 显示当前会话 token 用量与 USD 成本 |
| `/config` | 查看/编辑配置 |
| `/model [id]` | 查看或切换当前模型 |
| `/resume` | 列出可恢复的本目录历史会话 |
| `/init` | 在当前目录初始化 `CLAUDE.md` |
| `/status` | 显示当前会话状态 |
| `/login` `/logout` | 配置/清除 API 凭证 |
| `/doctor` | 环境诊断 |
| `/permissions [set <mode>]` | 查看/切换权限模式(Shift+Tab 也可循环切换) |
| `/thinking [on\|off]` | 切换 thinking 折叠/展开(Ctrl+O 也可) |
| `/effort [level]` | 设置模型 effort 级别 |
| `/fast` | 切换 fast 模式 |
| `/output-style` | 设置输出风格 |
| `/vim` | 切换 Vim / Normal 编辑模式 |
| `/voice` | 切换语音输入模式(需装 ASR 依赖) |
| `/diff` | 查看未提交改动与每轮 diff |
| `/branch` | 在当前点分叉出新会话 |
| `/export` | 导出当前对话到文件或 stdout |
| `/rewind` | 回退到对话中较早的点 |
| `/mcp` | 查看 MCP server 连接状态 |
| `/skills` | 列出可用 Skills |
| `/memory` | 内存/记忆管理 |
| `/agents` | 查看 agent 定义 |
| `/workflows` | 列出可用 workflow |
| `/exit` `/quit` | 退出 |

### Prompt 命令(注入提示词交模型处理)

这类命令把预设 prompt 拼进用户输入,交给模型执行:

`/commit` `/pr_comments` `/issue` `/review` `/security-review` `/bughunter` `/autofix` `/summary` `/recap` `/teleport` `/goal` `/attach` `/mode` `/poor` `/thinkback` `/feedback` `/perf-issue` `/explore` `/explain-code` `/init-verifiers` `/ultracode` `/dream` `/explain`

例如 `/commit` 会生成提交信息,`/review` 会做代码审查,`/security-review` 做安全审查。

---

## 六、工具清单

共 34 个工具,模型在 agentic 循环中按需调用。核心 8 个进 API schema,其余经 `SearchExtraTools` 发现后执行。

### 核心工具(8)

| 工具 | 作用 |
|------|------|
| `Read` | 读文件(cat -n 格式,支持 offset/limit) |
| `Write` | 写文件(自动建父目录) |
| `Edit` | 字符串替换(支持 replace_all) |
| `Glob` | 文件名 glob 匹配(`**/*.py`) |
| `Grep` | 内容正则搜索(ripgrep 风格) |
| `Bash` | 执行 shell 命令(只读判定 / 重定向检测 / allowlist) |
| `TodoWrite` | 任务清单管理(渲染待办勾选) |
| `Agent` | 启动子 agent 处理复杂子任务 |

### 文件状态保护(S3/S4)

`Read` 后会记录文件状态(mtime + 内容 hash);`Edit`/`Write` 执行前校验,若文件被外部改动则**拒绝编辑**并报 `File has been unexpectedly modified`,强制重新 `Read`。这防止覆盖用户在外部编辑器的改动。

### 扩展工具(26)

WebFetch / WebSearch / NotebookEdit / AskUserQuestion / EnterPlanMode / ExitPlanMode / Skill / CronCreate / CronDelete / CronList / MCPTool / SearchExtraTools / ExecuteExtraTool / Sleep / EnterWorktree / ExitWorktree / SendMessage / TaskCreate / TaskUpdate / TaskList / TaskGet / TaskOutput / TaskStop / LSP / Workflow / GoalTool

- **计划模式**:`EnterPlanMode` 进入只读规划,`ExitPlanMode` 提交计划待批准后执行
- **任务系统**:`Task*` 系列管理后台任务(创建/更新/查询/输出/停止)
- **MCP 工具**:`MCPTool` 路由调用已连接 MCP server 的工具(名 `mcp__server__tool`)
- **延迟工具**:`SearchExtraTools`(TF-IDF 检索)+ `ExecuteExtraTool`(执行发现的工具)

---

## 七、权限模型

### 权限模式(`--permission-mode` 或 `/permissions`)

| 模式 | 行为 |
|------|------|
| `default` | 只读工具放行,写操作询问 |
| `acceptEdits` | 工作目录内编辑自动放行(不问) |
| `plan` | 计划模式:所有写操作拒绝(只读规划) |
| `bypassPermissions` | 全部放行(危险,慎用) |
| `dontAsk` / `auto` / `bubble` | 其他模式变体 |

> `--dangerously-skip-permissions` 等价 `bypassPermissions`,用于自动化/CI。

### 运行时切换权限模式

REPL 内无需重启即可切换(下一轮立即生效):

- **Shift+Tab** -- 循环切换 `default` -> `acceptEdits` -> `plan` -> `bypassPermissions` -> `default`...;提示符显示彩色模式徽标(见[REPL 交互操作](#四repl-交互操作))
- **`/permissions`** -- 查看当前模式
- **`/permissions <mode>`** 或 **`/permissions set <mode>`** -- 设为指定模式(终端不识别 Shift+Tab 时兜底)

例:日常写代码切到 `acceptEdits`(Shift+Tab 一次)免去频繁 Y 确认;只让 AI 调研给方案时切到 `plan`。

### 规则配置(`settings.json`)

```json
{
  "permissions": {
    "allow": ["Bash(git *)", "Read", "Edit(src/**)"],
    "deny": ["Bash(rm -rf *)"],
    "ask": ["Bash(npm install)"]
  }
}
```

规则语法:`ToolName(pattern)`,pattern 支持 glob 路径匹配、命令前缀匹配(`git *`)、`None`(匹配该工具所有调用)。

### 规则来源优先级(8 来源)

deny > ask > checkPermissions > safetyCheck > bypass > allow > passthrough > 默认询问

- **deny** 规则最高优先,直接拒
- **deny 死循环防护**:连续 3 次或累计 20 次被拒,注入引导文案提示模型换策略(headless 模式下直接中止)

---

## 八、会话持久化与恢复

每轮对话自动持久化到 `~/.claude/projects/<encoded-cwd>/<session-id>.jsonl`(全量覆盖写 + 原子 rename,崩溃安全)。

### 恢复会话

```bash
python -m ccp --continue              # 继续最近一次会话(-c)
python -m ccp --resume                # 列出本目录历史会话供选择(-r)
python -m ccp --resume <session-id>   # 恢复指定会话
python -m ccp --session-id <uuid>     # 指定新会话 ID
```

REPL 内 `/resume` 同样列出可恢复会话。

### 分叉

`/branch` 在当前对话点分叉出新会话,保留原会话不变。

### 导出

`/export` 把当前对话导出为文件或 stdout(Markdown / JSON)。

---

## 九、CLAUDE.md 项目记忆

`CLAUDE.md` 是给 ccp 的项目级指令(代码风格、约定、注意事项),会自动注入系统提示。

### 多级发现(从 cwd 向上遍历合并)

```
~/.claude/CLAUDE.md          ← 用户全局
  └── /project/CLAUDE.md     ← 项目根
        └── /project/sub/CLAUDE.md   ← 子目录
```

支持的文件名:`CLAUDE.md` / `CLAUDE.local.md` / `.claude/CLAUDE.md`。

`/init` 在当前目录生成一个 `CLAUDE.md` 模板。

---

## 十、MCP 外部工具接入

连接 [Model Context Protocol](https://modelcontextprotocol.io) server,扩展工具/资源/prompts。

### 配置(`.mcp.json`)

项目根 `.mcp.json` 或 `~/.claude.json`:

```json
{
  "mcpServers": {
    "my-server": {
      "command": "python",
      "args": ["-m", "my_mcp_server"],
      "env": {"API_KEY": "xxx"}
    },
    "remote": {
      "type": "http",
      "url": "https://mcp.example.com/sse"
    }
  }
}
```

支持三种 transport:
- **stdio**:子进程,换行分隔 JSON-RPC
- **http**:Streamable HTTP + SSE 帧 + Mcp-Session-Id
- **sse**:legacy SSE 长连接

engine 启动时惰性连接,工具以 `mcp__<server>__<tool>` 命名注入。`/mcp` 查看连接状态。

```bash
# 相关环境变量
MCP_TIMEOUT=30000          # 连接超时(ms)
MCP_TOOL_TIMEOUT=...       # 工具调用超时
```

---

## 十一、Hooks 钩子

在特定事件触发外部脚本/HTTP 端点,实现自动化拦截、改写、注入。

### 8 个事件

`PreToolUse` / `PostToolUse` / `Stop` / `UserPromptSubmit` / `SessionStart` / `SessionEnd` / `PreCompact` / `PostCompact`

### 配置(`settings.json`)

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": "python check_script.py"}]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Write",
        "hooks": [{"type": "http", "url": "https://my-webhook.dev/hook"}]
      }
    ]
  }
}
```

- **matcher**:工具名精确 / 管道 `|` 分隔 / 正则
- **command hook** 退出码:`0`=成功 / `2`=阻断(blocking)/ 其他=非致命错误
- **command hook stdout**:以 `{` 起始按 JSON 解析,可返回 `decision`(approve/block)、`hookSpecificOutput.permissionDecision`(allow/deny/ask)、`additionalContext` 等

---

## 十二、压缩与上下文管理

长对话接近上下文窗口时自动压缩,避免 prompt-too-long。

### 四层压缩(由轻到重)

1. **MicroCompact**:清旧 tool_result 内容(保留结构),token/时间触发
2. **Session Memory Compact**:读 markdown 笔记做摘要(不调模型),保留近 10K–40K token(`ENABLE_KEXUEHE1L_SM_COMPACT=1` 启用)
3. **传统 API 摘要**:调模型生成对话摘要,PTL(prompt-too-long)重试截断兜底
4. **Context Collapse**:commit-log 投影 + drain(`KEXUEHE1L_CONTEXT_COLLAPSE=1` 启用)

### 相关环境变量

```bash
KEXUEHE1L_DISABLE_COMPACT=1                  # 关闭所有压缩(reactive + auto)
KEXUEHE1L_DISABLE_AUTO_COMPACT=1             # 仅关闭自动压缩
ENABLE_KEXUEHE1L_SM_COMPACT=1    # 启用 session memory 压缩
KEXUEHE1L_CONTEXT_COLLAPSE=1     # 启用 Context Collapse
KEXUEHE1L_AUTOCOMPACT_PCT_OVERRIDE=80 # 自动压缩阈值百分比覆盖
```

### 恢复机制

- **输出截断两阶段**:64K escalate + 恢复提示 ×3
- **prompt-too-long**:drain + reactive compact + 截断兜底
- **模型降级**:连续 529 ×3 → `KEXUEHE1L_FALLBACK_MODEL` 切换
- **autoCompact**:阈值自动压缩 + 熔断(连续失败 3 次停)

---

## 十三、成本追踪

按模型单价从 token usage 算 USD。

- REPL 内 `/cost` 查看当前会话累计用量与成本
- `--max-budget-usd <n>` 限制单次运行成本上限
- `--max-turns <n>` 限制 agent 轮次(默认 50)

> 注:openai/grok/gemini provider 无精确 token 计数(退回估算);bedrock/vertex/foundry 为 Anthropic-native 格式。

---

## 十四、测试与开发

### 运行测试

```bash
cd KEXUEHE1L-Code
python -m pytest -q                    # 全量(387 测试)
python -m pytest tests/test_compact.py -q    # 单文件
python -m pytest -k "permission" -q   # 按名筛选
```

> **重要**:部分测试依赖当前工作目录(如 `test_grep_content_mode` 用相对路径 `ccp/tools/registry.py`),**必须从 `KEXUEHE1L-Code` 目录运行**,否则会失败(已知 cwd 依赖,非回归)。

### 目录结构

```
KEXUEHE1L-Code/
  ccp/                源码包
    cli.py            入口 + flag 解析
    engine.py         QueryEngine 编排层
    query.py          agentic 循环(async generator)
    Tool.py           Tool 类型 + ToolUseContext
    tools/            工具实现
    api/              Anthropic Messages API(SSE 流式)+ 7 provider
    repl/             REPL + Rich 渲染
    commands/         斜杠命令
    config/           settings / auth / claudemd
    permissions/      权限规则引擎
    session/          会话持久化 + 消息类型
    services/
      mcp/            MCP 客户端
      hooks/          Hooks(8 事件)
      compact/        四层压缩 + token 估算
      context_collapse/
    utils/            cwd/tokens/git/abort/permissions
  pyproject.toml      包配置
  requirements.txt    依赖清单
  README.md           架构与特性总览
  USAGE.md            本文(使用手册)
```

---

## 十五、常见问题排查

### Q: 启动报 `asyncio.get_event_loop()` 错误

Python 3.14 移除了 `asyncio.get_event_loop()`。确保用 `asyncio.run()` 启动;ccp 内部已适配,若自定义脚本复用 ccp 模块注意此点。

### Q: Windows 终端显示乱码 / emoji 报编码错误

Windows GBK 终端不能编码部分字符。ccp 在 print 模式会重配 `sys.stdout` 为 UTF-8(`errors=replace`)。若仍有问题,设置终端编码为 UTF-8:

```bash
# PowerShell
chcp 65001
# 或设环境变量
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
```

### Q: `python -m ccp -p "say hi"` 无响应 / 报 401

- 检查 API key 是否配置:`/doctor` 或 `echo $KEXUEHE1L_API_KEY`
- 检查 `KEXUEHE1L_BASE_URL` 是否指向正确的端点
- 第三方兼容服务确认其支持 Anthropic Messages API 格式

### Q: 切换 provider 后行为异常

- 每个 provider 需独立的启用变量(`KEXUEHE1L_USE_<PROVIDER>=1`)
- 确认该 provider 的鉴权变量齐全(见 [README.md Provider 表](README.md#7-provider-切换p3))
- gemini 无默认模型映射,**必须**配 `GEMINI_MODEL` 或 `GEMINI_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL`

### Q: Edit 报 `File has been unexpectedly modified`

这是文件状态保护(见[工具清单](#六工具清单))。文件被外部改动后,ccp 拒绝覆盖。解决:重新 `Read` 该文件再 `Edit`。

### Q: 工具被拒(denial)/ 模型反复尝试同一被拒操作

连续 3 次被拒会触发引导文案。检查权限规则是否过严(`deny` 误伤),或切到 `acceptEdits` 模式放行工作目录内编辑。

### Q: 长对话变慢 / 报 prompt-too-long

让 ccp 自动压缩(`/compact` 或触发 autoCompact),或 `/clear` 清空重开。开启 session memory 压缩可保留摘要:`ENABLE_KEXUEHE1L_SM_COMPACT=1`。

### Q: heredoc / CJK 在 bash 脚本里被转码

Windows GBK 终端的 bash heredoc 里 CJK 字符会被转码。避免在 heredoc 放 CJK,改用文件或 Python 脚本处理。

### Q: Voice 语音输入装不上 sounddevice

```bash
conda install -c conda-forge sounddevice numpy
```

### Q: ChromeUse 报浏览器未找到

```bash
playwright install chromium
```

---

## 附录:环境变量速查表

### 基础(firstParty / 第三方兼容)

| 变量 | 说明 |
|------|------|
| `KEXUEHE1L_API_KEY` | API 密钥 |
| `KEXUEHE1L_BASE_URL` | API 地址(默认 `https://api.anthropic.com`) |
| `KEXUEHE1L_AUTH_TOKEN` | Bearer token(优先于 api key) |
| `KEXUEHE1L_CUSTOM_HEADERS` | 自定义请求头(每行 `Key: Value`) |
| `KEXUEHE1L_MODEL` | 默认模型 |
| `KEXUEHE1L_FALLBACK_MODEL` | 模型降级目标(529 ×3 后切换) |
| `KEXUEHE1L_MAX_OUTPUT_TOKENS` | 最大输出 token 上限覆盖 |

### Provider 切换

| Provider | 启用变量 |
|----------|----------|
| OpenAI 兼容 | `KEXUEHE1L_USE_OPENAI=1` |
| Grok (xAI) | `KEXUEHE1L_USE_GROK=1` |
| Gemini | `KEXUEHE1L_USE_GEMINI=1` |
| Bedrock (AWS) | `KEXUEHE1L_USE_BEDROCK=1` |
| Vertex (GCP) | `KEXUEHE1L_USE_VERTEX=1` |
| Foundry (Azure) | `KEXUEHE1L_USE_FOUNDRY=1` |

各 provider 鉴权/端点变量详见 [README.md](README.md#7-provider-切换p3)。

### MCP / Hooks / 压缩

| 变量 | 说明 |
|------|------|
| `MCP_TIMEOUT` | MCP server 连接超时(默认 30000ms) |
| `MCP_TOOL_TIMEOUT` | MCP 工具调用超时 |
| `KEXUEHE1L_DISABLE_COMPACT` | 关闭所有压缩 |
| `KEXUEHE1L_DISABLE_AUTO_COMPACT` | 仅关闭自动压缩 |
| `ENABLE_KEXUEHE1L_SM_COMPACT` | 启用 session memory 压缩 |
| `KEXUEHE1L_CONTEXT_COLLAPSE` | 启用 Context Collapse |
| `KEXUEHE1L_AUTOCOMPACT_PCT_OVERRIDE` | 自动压缩阈值百分比覆盖 |
| `KEXUEHE1L_ENABLE_SEARCH_EXTRA_TOOLS` | 延迟工具检索(默认开,`=0` 关) |
| `DISABLE_STREAMING_TOOL_EXECUTOR` | 关闭流式工具执行(回退批处理) |

### 行为调优

| 变量 | 说明 |
|------|------|
| `PYTHONUTF8=1` | 强制 Python UTF-8 模式(Windows 乱码用) |
| `PYTHONIOENCODING=utf-8` | 强制 stdout/stderr UTF-8 |

---

*本文档基于 ccp v2.8.3 源码核实编写。如发现与实际行为不符,以源码为准。*
