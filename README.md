# KEXUEHE1LCode Python (ccp)

Python 实现的交互式 AI 编码助手 CLI，灵感源自 Anthropic Claude Code。

> 本项目仅供学习研究用途。部分原生功能如接入IDE暂未实现。

## 快速开始

> **快速配置 API(推荐)**:Windows 双击 `setup.bat`,选择 API 格式(Anthropic / OpenAI 兼容),
> 填入 API Key 与模型名即可,配置写入 `.claude/settings.local.json`。也可按以下步骤手动操作。

实现效果如下:
<img width="1713" height="1150" alt="image" src="https://github.com/user-attachments/assets/87595839-74ec-46a7-b623-6b455f5934fe" />

```bash
cd KEXUEHE1L-Code
pip install -e .            # 安装(可选,也可直接 python -m ccp)

# 配置 API(三选一)
# 1) 环境变量(直连 Anthropic 或第三方兼容服务)
export KEXUEHE1L_API_KEY=sk-xxx
export KEXUEHE1L_BASE_URL=https://api.anthropic.com   # 可选,第三方兼容服务填其地址
# 2) REPL 内 /login 交互配置(Anthropic Compatible)

# 运行
python -m ccp                    # 交互 REPL
python -m ccp -p "列出当前目录文件"   # 非交互一次性查询(--print)
python -m ccp --version
```

## 五层架构

```
交互层  cli.py + repl/         ← src/screens/REPL.tsx + main.tsx
编排层  engine.py              ← src/QueryEngine.ts
核心循环 query.py              ← src/query.ts (while-true async generator)
工具层  Tool.py + tools/       ← src/Tool.ts + src/tools.ts + builtin-tools
通信层  api/client.py          ← src/services/api/claude.ts + client.ts
```

## 核心特性

- 流式 agentic 循环(对应原版 `query()` async generator)
- 核心工具:Bash / Read / Write / Edit / Glob / Grep / TodoWrite / Task(子 agent)
- REPL(rich 流式渲染 + prompt_toolkit 输入 + 权限确认弹窗)
- 斜杠命令:`/help /clear /compact /cost /config /model /resume /init /status /login /exit`
- 配置鉴权:settings.json 多层来源合并 + CLAUDE.md 多级发现 + `/login`
- 会话持久化:transcript JSONL + `--resume/--continue`
- 权限模型:8 来源优先级 + Allow/Ask/Deny + PermissionMode + 死循环防护
- 成本追踪:按模型单价从 token usage 算 USD
- 7 Provider 适配层(firstParty / OpenAI / Grok / Gemini / Bedrock / Vertex / Foundry,env 切换)
- **MCP 客户端**(P4):连接 stdio/http/sse MCP server,工具发现 + call_tool 路由 + 资源/prompts(对应 `.mcp.json` 配置)
- **Hooks**(P4):PreToolUse/PostToolUse/Stop/UserPromptSubmit/SessionStart/SessionEnd/PreCompact/PostCompact,command(shell)+http 两类(对应 settings.json `hooks`)
- **三层压缩**(P4):MicroCompact(清旧 tool_result)+ Session Memory Compact(markdown 笔记)+ 传统 API 摘要(PTL 重试)+ Context Collapse(commit-log 投影 + drain)+ postCompact 50K 重注入
- **恢复机制**(P4):输出截断两阶段(64K escalate + 注入恢复×3)、prompt-too-long(drain + reactive compact)、模型降级(529×3 -> FallbackTriggeredError)、denial tracking(3 连续/20 总上限)、autoCompact(阈值自动压缩 + 熔断)

## CLI 参数

```
-p, --print              非交互一次性查询
    --model <id>         指定模型
-r, --resume [<id>]      恢复会话
-c, --continue           继续最近会话
    --permission-mode    default|plan|acceptEdits|bypassPermissions
    --dangerously-skip-permissions
    --max-turns <n>
    --output-format      text|json|stream-json
    --allowedTools       逗号分隔允许的工具
    --add-dir <path>     额外工作目录
    --system-prompt      自定义系统提示
    --append-system-prompt
    --version / -v
```

## 环境变量

### 基础(firstParty / 第三方兼容)

| 变量 | 说明 |
|------|------|
| `KEXUEHE1L_API_KEY` | API 密钥 |
| `KEXUEHE1L_BASE_URL` | API 地址(默认 `https://api.anthropic.com`,第三方兼容服务改此项) |
| `KEXUEHE1L_AUTH_TOKEN` | Bearer token(优先于 api key;Vertex 亦可作 GCP token 透传) |
| `KEXUEHE1L_CUSTOM_HEADERS` | 自定义请求头(每行 `Key: Value`) |
| `KEXUEHE1L_MODEL` | 默认模型 |
| `KEXUEHE1L_MAX_OUTPUT_TOKENS` | 最大输出 token 上限覆盖 |

### 7 Provider 切换(P3)

置 `KEXUEHE1L_USE_<PROVIDER>=1` 切换适配层;所有 provider 统一 yield Anthropic 事件,上层循环零改动。

| Provider | 启用变量 | 鉴权 / 端点变量 |
|----------|----------|-----------------|
| **OpenAI 兼容** | `KEXUEHE1L_USE_OPENAI=1` | `OPENAI_API_KEY` `OPENAI_BASE_URL` `OPENAI_ORG_ID` `OPENAI_PROJECT_ID` `OPENAI_MODEL`/`OPENAI_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL` `OPENAI_ENABLE_THINKING` `OPENAI_MAX_TOKENS` |
| **Grok (xAI)** | `KEXUEHE1L_USE_GROK=1` | `GROK_API_KEY`/`XAI_API_KEY` `GROK_BASE_URL`(默认 `https://api.x.ai/v1`) `GROK_MODEL`/`GROK_DEFAULT_{...}_MODEL` |
| **Gemini** | `KEXUEHE1L_USE_GEMINI=1` | `GEMINI_API_KEY` `GEMINI_BASE_URL`(默认 `...googleapis.com/v1beta`) `GEMINI_MODEL`/`GEMINI_DEFAULT_{...}_MODEL`(无默认映射,必须配) |
| **Bedrock (AWS)** | `KEXUEHE1L_USE_BEDROCK=1` | `AWS_REGION`/`AWS_DEFAULT_REGION` `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`/`AWS_SESSION_TOKEN`(SigV4) 或 `AWS_BEARER_TOKEN_BEDROCK`(Bearer) 或 `KEXUEHE1L_SKIP_BEDROCK_AUTH=1`+`KEXUEHE1L_BASE_URL`(代理透传) |
| **Vertex (GCP)** | `KEXUEHE1L_USE_VERTEX=1` | `KEXUEHE1L_VERTEX_PROJECT_ID`/`GOOGLE_CLOUD_PROJECT` `CLOUD_ML_REGION` `KEXUEHE1L_AUTH_TOKEN` 或 `gcloud auth` 或 `GOOGLE_APPLICATION_CREDENTIALS`(服务账号 JSON,cryptography 可选) 或 `KEXUEHE1L_SKIP_VERTEX_AUTH=1` |
| **Foundry (Azure)** | `KEXUEHE1L_USE_FOUNDRY=1` | `KEXUEHE1L_FOUNDRY_RESOURCE`/`KEXUEHE1L_FOUNDRY_BASE_URL` `KEXUEHE1L_FOUNDRY_API_KEY` |

**Provider 代价**:openai/grok/gemini 无精确 token 计数(退回估算)、无全局 prompt 缓存(openai/grok 单会话 `prompt_cache_key`);bedrock/vertex/foundry 为 Anthropic-native 格式但剥离 `cache_control`/部分 beta。

### P4:MCP / Hooks / 压缩

| 变量 | 说明 |
|------|------|
| `MCP_TIMEOUT` | MCP server 连接超时(默认 30000ms) |
| `MCP_TOOL_TIMEOUT` | MCP 工具调用超时(默认 ~无限) |
| `KEXUEHE1L_DISABLE_COMPACT` | 关闭压缩(reactive + auto) |
| `KEXUEHE1L_DISABLE_AUTO_COMPACT` | 仅关闭自动压缩 |
| `ENABLE_KEXUEHE1L_SM_COMPACT` | 启用 session memory 压缩 |
| `KEXUEHE1L_CONTEXT_COLLAPSE` | 启用 Context Collapse 子系统 |
| `KEXUEHE1L_AUTOCOMPACT_PCT_OVERRIDE` | 自动压缩阈值百分比覆盖 |
| `KEXUEHE1L_FALLBACK_MODEL` | 模型降级目标(529 连续 3 次后切换) |

**Hooks 配置**(`.claude/settings.json`):
```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo checked"}]}
    ]
  }
}
```
command hook:exit 2=阻断 / 0=成功 / 非0非2=非致命错误;stdout `{` 起始按 JSON 解析(`decision`/`hookSpecificOutput.permissionDecision` allow/deny/ask)。

## 目录

```
ccp/
  cli.py            入口 + flag 解析
  api/              Anthropic Messages API 客户端(SSE 流式)
  Tool.py           Tool 类型 + ToolUseContext
  tools/            核心工具实现
  query.py          agentic 循环
  engine.py         QueryEngine 编排层
  repl/             REPL + rich 渲染
  commands/         斜杠命令
  config/           settings / auth / claudemd
  permissions/      权限规则引擎
  session/         会话持久化 + 消息类型
  cost/             成本追踪
  constants/        系统提示 + 工具白名单
  services/
    mcp/            MCP 客户端(JSON-RPC + stdio/http/sse transport)
    hooks/          Hooks(command + http,8 事件)
    compact/        三层压缩 + token 估算 + postCompact 重注入
    context_collapse/  Context Collapse(commit-log 投影 + drain)
  utils/            cwd/config/tokens/git/abort/permissions/denial_tracking
```
