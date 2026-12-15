# web-leader-mcp

**让没有本地终端权限的网页端 AI（Gemini 网页端、Claude / ChatGPT 远程 MCP 等）当你的本地多 Agent 总控 Leader**：通过一个本地 MCP 服务，异步调度本机已安装的编程 Agent CLI（Codex、Claude Code、AGY、DeepSeek Harness 等），自动收活验收。

## 为什么要做这个项目

| 场景 | 主助手是谁 | 做法 |
|---|---|---|
| 主助手本身是 Claude Code / Codex / Cursor 这类**本地终端工具** | 主助手在本机运行 | 用上游 `team` Skill 就能直接调用本机其他 CLI |
| 主助手是 Gemini 网页端、Claude / ChatGPT 等**网页端 AI** | 主助手没有本地终端权限 | **本项目 `web-leader-mcp`**：本地 MCP 服务 + 配套 Skill，让网页端 AI 当本地多 Agent 总控 Leader |

网页端 AI 的核心痛点有两个：一是碰不到你的本机文件与 CLI，二是网页端 MCP 连接器常有**短请求超时**。`web-leader-mcp` 的解法是：

- 用本地 MCP 服务把「工作区读写检索 + 本机 CLI 派活」暴露给网页端连接器；
- 用**异步任务队列**根治短超时：`start_agent_task` 立即返回 `job_id`，后台跑子 Agent，Leader 再短轮询 `get_task_status` 收报告。

> 本项目是一个**本地 MCP 服务 + 配套 Skill**，不内置公网隧道，也不提供公共域名。默认只读、默认仅回环监听 `127.0.0.1`，请勿在未加访问控制的情况下直接公开服务地址。

## 懒人入口：让你的本地 AI Agent 自动拉取并安装

如果你在用 Codex、Claude Code、Cursor、Antigravity 或 DeepSeek Harness 等本地 AI 编程 Agent，可以直接把下面这句话复制给它，让它读取本仓库根目录的 `AGENTS.md`，自动完成环境搭建、本机 CLI 探测和配置生成：

```text
请阅读本仓库根目录的 AGENTS.md，严格按其中的自动引导部署 SOP，帮我在本机完成 web-leader-mcp 的环境搭建、探测已安装的编程 Agent CLI、生成 agents.json 和 start-leader.ps1；需要我确认的白名单目录、写权限和接入方式先问我，最后引导我在网页端连接器完成验收。
```

`AGENTS.md` 里写好了分步 SOP、与用户的交互确认点、验收步骤和必须遵守的红线（不打印密钥、默认只读、不擅自开放白名单）。

## 架构与工作流

```text
┌──────────────────────────────┐
│  Leader AI（网页端 / 远程 MCP） │  ← Gemini 网页端 / Claude / ChatGPT 等
│  写计划 · 拆任务 · 收活验收     │     也可以是 Claude Desktop / Cursor（stdio）
└──────────────┬───────────────┘
               │ 公网 HTTPS + 鉴权（header / path）
               ▼
┌──────────────────────────────┐
│  本地隧道 / 反向代理            │  ← ngrok / Tailscale Funnel / Cloudflare Tunnel / VPS
└──────────────┬───────────────┘
               │ http://127.0.0.1:47800/mcp
               ▼
┌──────────────────────────────┐
│  web-leader-mcp（本仓库）      │  ← Python 3.12 / FastMCP
│  鉴权 · 白名单校验 · 任务编排   │
│  异步任务队列 · 报告落盘        │
└───────┬──────────────┬───────┘
        │ 子进程        │ 工作区读写 / 检索
        ▼              ▼
┌──────────────┐  ┌──────────────────────────┐
│ 本地 CLI Agent │  │ 目标工作区 Workspace       │
│ Codex / Claude│  │ .tmp/tasks · .tmp/out     │
│ AGY / DSH ... │  │ git status · diff         │
└──────────────┘  └──────────────────────────┘
```

典型工作流：Leader 先调用 `list_team` 核对可用 Agent 与白名单；用 `list_dir` / `read_file` 读现场并拆任务；把只读或动手任务写成自包含任务书，用 `start_agent_task` 异步派活，`get_task_status` 轮询结果；最后用 `check_workspace` 与 `read_file` 收活验收。

## 核心特性

- **网页端异步总控**：`start_agent_task` 立即返回 `job_id`，长任务不再卡网页端请求超时；`get_task_status(job_id, wait_sec=15)` 短等待轮询，报告过长时用 `read_file` 分段读取。
- **配置驱动、去硬编码**：Agent 的命令、参数、模型、输入/输出方式都写在 `agents.json`（从 `agents.example.json` 复制），新增或切换 CLI 不需要改服务端代码。加载顺序：`WLM_AGENTS_CONFIG` → 仓库 `agents.json` → `agents.example.json` → 内置最小兜底。
- **默认只读的安全边界**：目录白名单 `WLM_ALLOWED_ROOTS` 必须显式配置，未配置时拒绝所有工作目录；`write` 模式、`write_file` 与自定义 `out_file` 默认关闭（需 `WLM_ALLOW_WRITE=1`）；HTTP 仅监听 `127.0.0.1` 并强制鉴权。
- **配套 Skill 开箱即用**：`skills/team-leader` 提供 Leader 派活流程与 CLI 参考清单；`skills/setup-team` 引导你检查本机 CLI、试跑命令、建 `~/.agents/team.md` 模型表并同步 `agents.json`。
- **工作区辅助工具齐全**：目录浏览、分页读取、关键词检索、git 状态检查、报告读取，全部限制在白名单目录内，并跳过符号链接 / 目录联接与越界路径。

## 快速开始（网页端完整链路，4 步）

要求：Python 3.12（Windows 优先，POSIX 可用基础读写与部分 Agent）。所有命令默认在仓库根目录执行。

### 第 1 步：克隆、建虚拟环境、安装依赖并跑冒烟测试

```powershell
git clone https://github.com/FKinght/web-leader-mcp web-leader-mcp
cd web-leader-mcp

# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe smoke_test.py
```

```bash
# macOS / Linux
python3.12 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python smoke_test.py
```

`smoke_test.py` 不需要模型账户，会验证白名单读取、越界拒绝、路径穿越拒绝、写保护、配置动态加载、异步任务与 HTTP 鉴权拦截等行为；全部通过会输出 `OK`。

### 第 2 步：生成本机 `agents.json` 并核对 CLI

```powershell
Copy-Item agents.example.json agents.json
```

打开 `agents.json`，**只保留本机实际安装的 CLI 条目**，按需修改命令、模型与只读/写参数：

- `command` / `windows_command`：通用命令名与 Windows 下优先尝试的命令（如 `codex.cmd`）；
- `fallback_paths`：可选回退路径，支持 `${HOME}`、`${USERPROFILE}`、`${LOCALAPPDATA}`、`${APPDATA}`；
- `input_mode`：`stdin` / `task_file_prompt` / `prompt_arg`；
- `output_mode`：`file_arg`（写 `{out_file}`）或 `stdout`（把输出写入报告文件）；
- `args_readonly` / `args_write`：分别用于只读与写模式，支持 `{out_file}`、`{task_file}`、`{prompt}` 占位符。

`agents.json` 已被 `.gitignore` 忽略，请勿提交。常见 CLI 的无头与只读写法可参考 [`skills/team-leader/references/clis.md`](skills/team-leader/references/clis.md)。生成后可用 `list_team`（第 4 步）确认每个 Agent 的 `available` 状态。

### 第 3 步：获取公网 HTTPS 域名并启动服务（重点）

开源项目**不提供公共域名**。你只需要一个 HTTPS 公网入口指向本机 `127.0.0.1:47800`，2 分钟即可免费申请或复用自己已有的域名。四种主流方案对比：

| 方案 | 适合谁 | 域名特点 | 启动命令（示例） |
|---|---|---|---|
| **ngrok 免费静态域名**（新手最推荐） | 第一次接入网页端 | 注册免费送 1 个固定 `*.ngrok-free.dev` 静态域名，**重启不用改连接器 URL** | `ngrok http 47800 --url=<你的静态域名>` |
| **Tailscale Funnel** | 已在用 Tailscale 的用户 | 免费固定 `*.ts.net` 域名，需要在 Tailscale 控制台开启 Funnel | `tailscale funnel 47800` |
| **Cloudflare Tunnel** | 想临时体验，或已有 Cloudflare 托管域名 | 临时体验用 `*.trycloudflare.com`（每次重启地址会变）；有自己的域名可在 Zero Trust 永久绑定子域名 | `cloudflared tunnel --url http://127.0.0.1:47800` |
| **自有 VPS + Caddy / frp** | 追求数据不过第三方隧道 | 用你自己的域名与证书 | 在 VPS 上反代到隧道的 frp / 经 frp 转发到本机 `47800` |

> 上表命令中的 `<你的静态域名>` 请替换为你自己在 ngrok 控制台拿到的域名，例如 `your-domain.ngrok-free.dev`。

**方式 A：Windows 一键脚本（推荐）**

```powershell
Copy-Item start-leader.example.ps1 start-leader.ps1
```

编辑 `start-leader.ps1` 顶部配置区：`$AllowedRoots`（你的专用工作区白名单，勿填系统目录、用户主目录、整个磁盘根目录或本仓库目录）、`$AllowWrite`（默认 `"0"` 只读）、`$AuthMode`（默认 `"header"`）、`$Port`（默认 `47800`）、`$TunnelMode`（`"none"` / `"ngrok"` / `"cloudflared"` / `"tailscale"`）、`$NgrokDomain`（仅 ngrok 用）。然后运行：

```powershell
.\start-leader.ps1
```

脚本会设置环境变量、启动 `server.py --transport http --host 127.0.0.1 --port 47800`、按 `$TunnelMode` 启动隧道；退出时自动清理本地服务进程。**它只提示密钥位置（`secret.txt` 或环境变量 `WLM_SECRET`），不会打印密钥明文。**

**方式 B：手动启动**

```powershell
# Windows PowerShell：先设置白名单（必需）
$env:WLM_ALLOWED_ROOTS = "<专用工作区绝对路径>"
$env:WLM_ALLOW_WRITE = "0"
$env:WLM_AUTH_MODE = "header"
$env:WLM_EXPOSE_LOCAL_PATHS = "0"

# 启动 HTTP MCP（仅回环监听；默认 header 鉴权，固定路径 /mcp）
.\.venv\Scripts\python.exe server.py --transport http --host 127.0.0.1 --port 47800
```

```bash
# macOS / Linux
export WLM_ALLOWED_ROOTS="<专用工作区绝对路径>"
export WLM_ALLOW_WRITE=0 WLM_AUTH_MODE=header WLM_EXPOSE_LOCAL_PATHS=0
./.venv/bin/python server.py --transport http --host 127.0.0.1 --port 47800
```

另开一个终端启动上表任一隧道命令。说明：

- 多个白名单目录用系统路径分隔符分隔：Windows 用 `;`，POSIX 用 `:`。
- 密钥优先取环境变量 `WLM_SECRET`（至少 16 位可打印 ASCII；`path` / `both` 模式下仅允许 URL 安全字符 `[A-Za-z0-9._~-]`）；未设置时首次启动自动生成并写入仓库目录的 `secret.txt`。
- 启动日志只打印 `HTTP auth=<模式>, secret length=<长度>`，不会打印密钥明文；`runtime.json` 只记录 `pid`、`host`、`port`、`auth_mode`、`started_at`，不含密钥。
- `/healthz` 默认同样受鉴权保护；只有设置 `WLM_PUBLIC_HEALTHZ=1` 才允许未鉴权的 `GET /healthz`。
- 隧道暴露到公网时必须叠加访问控制，详见 [`SECURITY.md`](SECURITY.md)。

### 第 4 步：填入网页端 MCP 连接器并验收

1. 在网页端 AI（Gemini 网页端、Claude / ChatGPT 等）的 MCP 连接器设置中新增远程连接器，按 `WLM_AUTH_MODE` 填写：

   | 鉴权模式 | 连接器 URL | 自定义请求头 |
   |---|---|---|
   | `header`（默认，推荐） | `https://<你的公网域名>/mcp` | `Authorization: Bearer <secret.txt 里的密钥>` 或 `X-WLM-Token: <secret.txt 里的密钥>` |
   | `path`（仅当连接器只能填单个 URL） | `https://<你的公网域名>/mcp/<secret.txt 里的密钥>` | 不需要 |

   密钥在本机仓库目录的 `secret.txt` 中（或你设置的 `WLM_SECRET`），请**在本机自行打开查看**，不要发到聊天、截图或日志里。

2. 导入 Skill：把 `skills/team-leader` 上传 / 导入到支持 Skill 的网页端客户端（`skills/setup-team` 可选）。

3. 在网页端**新建对话**，输入 `@`，从菜单中选择你的连接器（例如 `Web Leader MCP`），发送验收请求：

   > 请调用 `list_team`，只报告可用的 Agent 与白名单检查结果，不要修改任何文件。

4. 验收标准：**能看到真实的 MCP 工具调用记录**，且返回的 `agents` 与 `agents.json` 一致；仅看到模型自己列出的预设名单不能证明本机已连接。链路打通后，即可用 `team-leader` Skill 让网页端 Leader 派活给本地子 Agent。

## 补充：纯本地客户端（stdio 模式，无需域名与隧道）

如果你只在本地使用 Claude Desktop、Cursor 等桌面客户端，不需要公网域名与隧道，直接用 stdio 启动。在可信 MCP 客户端中添加配置：命令为虚拟环境 `python.exe` 的绝对路径，参数为 `server.py` 的绝对路径，并设置至少以下环境变量：

```json
{
  "mcpServers": {
    "web-leader-mcp": {
      "command": "<仓库目录>\\.venv\\Scripts\\python.exe",
      "args": ["<仓库目录>\\server.py"],
      "env": {
        "WLM_ALLOWED_ROOTS": "<专用工作区绝对路径1>;<专用工作区绝对路径2>",
        "WLM_ALLOW_WRITE": "0"
      }
    }
  }
}
```

POSIX 下把 `command` 换成 `<仓库目录>/.venv/bin/python`、多个白名单目录用 `:` 分隔。stdio 模式不启动 HTTP，也不需要 `WLM_AUTH_MODE` / 隧道。

## 环境变量对照表

| 变量 | 默认值 | 说明 |
|---|---|---|
| `WLM_ALLOWED_ROOTS` | 空（拒绝所有目录） | 允许访问的工作区根目录白名单，多个用路径分隔符分隔（Windows `;`，POSIX `:`）。未配置时所有需要 `workdir` 的工具都会拒绝。 |
| `WLM_ALLOW_WRITE` | `0` | 设为 `1` 才允许 `mode="write"` 的 Agent 任务、`write_file` 以及调用方自定义 `out_file`。 |
| `WLM_AGENTS_CONFIG` | 空 | 指定 Agent 配置文件路径。加载顺序：`WLM_AGENTS_CONFIG` → 仓库目录 `agents.json` → `agents.example.json` → 内置最小兜底。 |
| `WLM_SECRET` | 自动生成 | HTTP 鉴权密钥。建议长度 ≥16；`path` / `both` 模式下只允许 URL 安全字符 `[A-Za-z0-9._~-]`。 |
| `WLM_AUTH_MODE` | `header` | HTTP 鉴权模式：`header`（固定路径 `/mcp` + 请求头，默认）/ `path`（路径 `/mcp/<密钥>`）/ `both`（两者均可）。 |
| `WLM_TEAM_FILE` | `~/.agents/team.md` | `list_team` 读取的模型表路径。 |
| `WLM_MAX_READ_BYTES` | `2097152` | 单个文件读取/报告返回的字节上限（默认 2 MB），超限拒绝或截断。 |
| `WLM_EXPOSE_LOCAL_PATHS` | `0` | 设为 `1` 时对外返回完整本机绝对路径（含 CLI 路径、白名单路径等），仅用于本机排障。 |
| `WLM_ANTI_NESTING_HEADER` | 内置防套娃提示头 | 追加到每份任务书开头的防套娃约束文本；设为空可关闭。 |
| `WLM_PUBLIC_HEALTHZ` | `0` | 设为 `1` 时允许未经鉴权的 `GET /healthz` 存活检查；默认不公开暴露。 |

> 服务**不会**自动加载 `.env` 文件；`.env.example` 只是变量与默认值的参考样例。

## MCP 工具清单（12 个）

| 工具 | 作用 | 关键参数 | 备注 |
|---|---|---|---|
| `list_team` | 查看已配置 Agent、CLI 可用状态、目录白名单与 `team.md` | 无 | 派活前先调用；默认不暴露完整本机路径 |
| `start_agent_task` | 异步派活，立即返回 `job_id` | `agent`, `mode`, `task`, `workdir`, `out_file?`, `timeout_sec?` | **网页端首选**，防 HTTP 超时 |
| `get_task_status` | 查询任务状态并返回报告 | `job_id`, `wait_sec?`, `max_report_chars?` | 可用短等待（0~25 秒）减少轮询；报告可按需读全文 |
| `list_tasks` | 列出最近任务 | `limit?` | 查看历史 job 状态 |
| `cancel_task` | 终止运行中的任务 | `job_id` | 仅作用于仍在运行的活跃进程 |
| `dispatch_agent` | 同步派活并等待结果 | 同 `start_agent_task` | 仅本地 stdio 或 30 秒内极短任务使用 |
| `list_dir` | 浏览工作区目录结构 | `workdir`, `relative_path?`, `max_depth?`, `max_entries?` | 自动忽略 `.git` / `node_modules` / `.venv` 等 |
| `read_file` | 分页读取文本文件 | `workdir`, `relative_path`, `start_line?`, `max_lines?` | 受 `WLM_MAX_READ_BYTES` 限制 |
| `write_file` | 写入或追加文本文件 | `workdir`, `relative_path`, `content`, `mode?` | 需 `WLM_ALLOW_WRITE=1` |
| `search_text` | 工作区内关键词检索 | `workdir`, `query`, `relative_path?`, `glob?`, `max_matches?` | 不区分大小写，跳过超限/非 UTF-8 文件 |
| `check_workspace` | 查看 `git status` 与 `diff --stat` | `workdir`, `include_diff_stat?` | 用于收活验收 |
| `read_report` | 读取工作区内的完整报告文件 | `workdir`, `relative_path` | 兼容旧版报告路径 |

`agent` 与 `mode` 的取值来自你本机配置：`mode` 为 `readonly` 或 `write`；`agent` 需在 `agents.json` 中已配置（如 `codex`、`claude`、`agy-gemini`、`dsh-deepseek` 等，以 `list_team` 返回为准）。子 Agent 的模型名、命令和只读/写参数都在 `agents.json` 中维护，格式见 `agents.example.json`。

## 配套 Skill 使用方法

本仓库的 `skills/` 目录包含两个可直接使用的 Skill：

- **`skills/team-leader`**：给 Leader AI 的调度流程 Skill，覆盖「`list_team` 核对现场 → 读现场拆任务 → 严分 `readonly` / `write` → 写带防套娃约束的任务书 → `start_agent_task` + `get_task_status` 异步派活 → `check_workspace` / `read_file` 收活验收」。并附带 `references/clis.md`（常见编程 Agent CLI 无头与只读参数清单）、`references/windows.md`（PowerShell 注意事项）、`references/team.example.md`（通用模型表样例）。
- **`skills/setup-team`**：带用户检查本机 CLI、询问付费方式与模型长短、打分定规矩、试跑命令、生成 `~/.agents/team.md`，并提醒把试跑通过的 CLI 参数同步写入 `agents.json` 供 MCP 服务读取。

使用方式：

1. 把 `skills/team-leader`、`skills/setup-team` 放入你所用客户端的 Skills 目录，或在支持导入 Skill 的网页端 / 客户端中作为 Skill 上传。
2. 先运行 `setup-team` 建模型表并同步 `agents.json`；之后用 `team-leader` 指导 Leader 派活。
3. **网页端 MCP 连接器实用提示**：在已配置好 `web-leader-mcp` 连接器的网页端新建对话，输入 `@`，从菜单中选择你的连接器（例如 `Web Leader MCP`）即可触发加载；可以先发送「请调用 `list_team`，检查可用的 Agent，只报告 CLI 是否可用与白名单目录」来确认链路。仅看到模型自己列出的预设名单不能证明本机已连接，必须看到实际工具调用记录。

## 安全与权限提醒

- 目录白名单**不是**操作系统沙箱；子 Agent 以当前系统账户权限运行，请只使用专用工作区与不含敏感信息的数据，必要时使用隔离账户、容器或虚拟机。
- 默认只读：`write` 模式、`write_file` 与自定义 `out_file` 默认关闭；只读任务仍会在工作区 `.tmp/` 生成任务与报告文件，并在服务目录 `jobs/` 写入任务记录，任务内容也会发送给对应模型提供商。
- HTTP 仅允许监听 `127.0.0.1`；请用 `WLM_SECRET` 设置强密钥。网页端支持自定义请求头时务必使用默认 `WLM_AUTH_MODE=header`；仅当连接器只能填单个 URL 时才退回 `path` 模式，并叠加隧道访问控制（如 ngrok 自带认证、IP 白名单）、用完即关隧道、默认只读与定期轮换 `secret.txt`。
- 严禁提交或分享 `secret.txt`、`runtime.json`、`jobs/`、`.tmp/`、`.env`、`agents.json`、`start-leader.ps1` 等含凭据或本机信息的文件；`secret.txt`、`runtime.json`、`agents.json`、`start-leader.ps1` 已在 `.gitignore` 中忽略。

完整威胁模型、漏洞反馈方式与已知边界请阅读 [`SECURITY.md`](SECURITY.md)。

## 致谢与许可

- 调度思路与部分 Skill 设计参考并致谢 [Nagi Studio 的 team / setup-team](https://github.com/nagi-studio/skills/tree/80c8cae1ff2da9ff95d03f7c306a4307aa7ecb7b/skills/rookie)，其 MIT 许可声明保留在 [`NOTICE.txt`](NOTICE.txt)。
- 本项目整体采用 [MIT License](LICENSE)，Copyright (c) 2026 web-leader-mcp contributors。
