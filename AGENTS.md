# AGENTS.md — 本地 AI 编程 Agent 自动部署指南

本文件写给直接拉取本仓库的本地 AI 编程 Agent（Codex、Claude Code、Cursor、Antigravity、DeepSeek Harness / DSH 等）。

目标：在不泄露密钥、不越权、不擅自开启写权限的前提下，帮用户完成环境搭建、本机 CLI 探测和配置生成，把**网页端 AI（Gemini 网页端、Claude / ChatGPT 远程 MCP 等）接成「本地多 Agent 总控 Leader」**。

---

## 1. 项目定位与架构速览（10 秒看懂）

`web-leader-mcp` 是一个**本地 MCP 服务 + 配套 Skill**：让支持 MCP 的 Leader AI（优先面向没有本地终端权限的网页端 AI）通过 MCP 工具读写白名单工作区、**异步**调度本机已安装的编程 Agent CLI，并收活验收。

| 路径 | 作用 |
|---|---|
| `server.py` | MCP 服务主程序（Python 3.12 / FastMCP）。`--transport stdio` 给本地客户端；`--transport http` 给网页端连接器（仅监听 `127.0.0.1`，默认 `header` 鉴权）。 |
| `agents.example.json` | 本机 CLI 子代理配置模板：`command`、`windows_command`、`fallback_paths`、`input_mode`、`output_mode`、`args_readonly`、`args_write`。复制为 `agents.json` 后按本机实际安装的 CLI 修改。 |
| `.env.example` | 全部环境变量及默认值样例（`WLM_ALLOWED_ROOTS`、`WLM_ALLOW_WRITE`、`WLM_AUTH_MODE` 等）。仅作参考，服务**不会**自动加载 `.env`。 |
| `start-leader.example.ps1` | Windows 一键启动模板（HTTP + 可选 ngrok / cloudflared / tailscale 隧道）。复制为 `start-leader.ps1` 并填写后使用；`start-leader.ps1` 已被 `.gitignore` 忽略。 |
| `smoke_test.py` | 冒烟测试，不需要模型账户，验证白名单、越界拒绝、路径穿越拒绝、写保护、配置动态加载与 HTTP 鉴权。 |
| `skills/team-leader/` | 给 Leader AI 的调度 Skill（派活流程 + `references/clis.md` 常见 CLI 无头/只读参数清单 + `references/windows.md` PowerShell 注意事项）。 |
| `skills/setup-team/` | 带用户建 `~/.agents/team.md` 模型表并同步 `agents.json` 的 Skill。 |

关键机制：

- **配置驱动**：Agent 的命令、参数、模型都写在 `agents.json`（加载顺序：`WLM_AGENTS_CONFIG` → 仓库 `agents.json` → `agents.example.json` → 内置最小兜底），切换 CLI 不需要改 `server.py`。
- **网页端异步派活**：网页端 MCP 连接器常有短超时，派活首选 `start_agent_task`（立即返回 `job_id`）+ `get_task_status` 轮询，不要用同步的 `dispatch_agent`。
- **默认安全边界**：`WLM_ALLOWED_ROOTS` 为空时拒绝所有工作目录；`WLM_ALLOW_WRITE=0` 时 `write` 模式与 `write_file` 均被拒绝；HTTP 仅监听 `127.0.0.1` 且强制鉴权。

---

## 2. 自动引导部署 SOP

> 依次执行以下步骤。**Step 3 必须向用户提问并等待确认，禁止擅自决定。**

### Step 1：检查 Python 3.12 环境并验证基础功能

在仓库根目录执行。

Windows（PowerShell）：

```powershell
python --version   # 需要 Python 3.12.x；不是 3.12 时先询问用户可用的 python3.12 解释器路径
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe smoke_test.py
```

macOS / Linux：

```bash
python3.12 --version
python3.12 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python smoke_test.py
```

完成标准：`smoke_test.py` 退出码为 0（Windows 若打印 `SKIP Windows symlink permission` 属于正常现象）。

### Step 2：探测本机编程 Agent CLI 并生成本机配置

1. 先阅读 `skills/team-leader/references/clis.md`，了解常见编程 Agent CLI 的无头命令、只读写法与只读强度分档。
2. 探测本机是否已安装这些 CLI（**只认真实找到的命令**）：
   - Windows（PowerShell）：
     ```powershell
     Get-Command codex, claude, agy, dsh, gemini, cursor-agent, qwen, kimi -ErrorAction SilentlyContinue | Select-Object Name, Source
     ```
   - macOS / Linux：
     ```bash
     for c in codex claude agy dsh gemini cursor-agent qwen kimi; do command -v "$c"; done
     ```
3. 基于 `agents.example.json` 生成本机 `agents.json`（放在仓库根目录）：
   - **只保留实际安装且可用的 CLI 条目**；未安装的条目直接删除，不要编造假路径或占位命令；
   - 参数不确定时先运行 `<命令> --help` 核对，再通过 `list_team` 确认该 Agent 的 `available` 为 `true`；
   - `agents.json` 已被 `.gitignore` 忽略，不要提交，也不要把其中含本机用户名/绝对路径的内容贴到聊天或截图里。
4. （可选）询问用户是否需要生成 `~/.agents/team.md` 模型表：可参考 `skills/team-leader/references/team.example.md`，或在支持 Skill 的客户端中运行 `skills/setup-team`。模型表内容需经用户确认后再写入。

### Step 3：向用户确认 3 项配置（必须询问，禁止擅自决定）

在写入任何启动脚本或启动服务之前，逐项向用户提问并等待明确答复：

1. **白名单目录 `WLM_ALLOWED_ROOTS`**：允许本服务访问哪些工作区目录？
   - 提醒用户：**不要**填系统目录（如 `C:\Windows`、`C:\Program Files`、`/etc`、`/usr`）、用户主目录、整个磁盘根目录（如 `C:\`、`D:\`）或本服务仓库目录本身；建议只填一个干净的项目工作区。
   - 多个目录用系统路径分隔符分隔：Windows 为 `;`，macOS / Linux 为 `:`。
2. **是否开启写权限 `WLM_ALLOW_WRITE`**：默认建议先设 `WLM_ALLOW_WRITE=0` 跑通只读链路；确认只读无误后，再由用户决定是否改为 `1`。
3. **接入方式**：网页端远程 MCP（需要公网 HTTPS 域名 / 隧道）还是本地桌面客户端（stdio，无需域名与隧道）？
   - 若选**网页端**，继续询问：
     - 偏好的隧道方案：ngrok 免费静态域名 / Tailscale Funnel / Cloudflare Tunnel / 自有反向代理（VPS + Caddy / frp）；
     - 网页端连接器是否支持自定义请求头（决定 `WLM_AUTH_MODE=header` 还是 `path`）：支持则使用默认 `header`；**仅支持填单个 URL 时**才退回 `path`（`/mcp/<密钥>`）。
   - 若选**本地桌面客户端**：直接走 stdio，无需隧道与 `WLM_AUTH_MODE`。

### Step 4：生成启动脚本 / 启动命令并填入用户确认的参数

**Windows（网页端 HTTP 模式）**：

```powershell
Copy-Item start-leader.example.ps1 start-leader.ps1
```

编辑 `start-leader.ps1` 顶部的配置区块，填入 Step 3 用户确认的值：

- `$AllowedRoots`：用户确认的白名单目录（占位符 `D:\my-workspace` 必须替换）；
- `$AllowWrite`：默认 `"0"`；
- `$AuthMode`：网页端支持自定义 Header 用 `"header"`；仅支持填单个 URL 用 `"path"`；
- `$Port`：默认 `47800`；
- `$TunnelMode`：`"none"` / `"ngrok"` / `"cloudflared"` / `"tailscale"`；
- `$NgrokDomain`：仅 ngrok 模式填写，例如 `"your-domain.ngrok-free.dev"`。

然后运行：

```powershell
.\start-leader.ps1
```

脚本兼容 Windows PowerShell 5.1 与 PowerShell 7，**不会打印 `secret.txt` 明文**，退出时会一并清理本地服务进程。

**macOS / Linux（POSIX）**：生成等价的启动命令并填入用户确认的值（示例）：

```bash
export WLM_ALLOWED_ROOTS="<用户确认的白名单目录>"
export WLM_ALLOW_WRITE=0
export WLM_AUTH_MODE=header
export WLM_EXPOSE_LOCAL_PATHS=0
./.venv/bin/python server.py --transport http --host 127.0.0.1 --port 47800
```

另开一个终端，按用户选择的隧道方案启动隧道（示例，域名/端口按用户确认值替换）：

```bash
ngrok http 47800 --url=<你的静态域名>                # ngrok 免费静态域名
cloudflared tunnel --url http://127.0.0.1:47800      # Cloudflare Tunnel 临时地址
tailscale funnel 47800                               # Tailscale Funnel
```

### Step 5：网页端验收步骤

1. 确认本地服务与隧道都已启动，从隧道控制台获取公网 HTTPS 域名（例如 `https://your-domain.ngrok-free.dev`，以实际输出为准）。
2. 指导用户在网页端 AI（Gemini / Claude / ChatGPT 等）的 MCP 连接器设置里新增远程连接器：
   - `WLM_AUTH_MODE=header`（默认）：URL 填 `https://<公网域名>/mcp`，在自定义请求头中加 `Authorization: Bearer <密钥>` 或 `X-WLM-Token: <密钥>`；
   - `WLM_AUTH_MODE=path`（仅支持填单个 URL 时）：URL 填 `https://<公网域名>/mcp/<密钥>`。
3. 告知用户密钥位置：**由用户本机自行打开**仓库目录的 `secret.txt` 查看（首次启动自动生成；若设置了环境变量 `WLM_SECRET` 则以该变量为准）。**不得由 Agent 读取并打印明文密钥。**
4. 导入 Skill：把 `skills/team-leader` 上传 / 导入到支持 Skill 的网页端客户端（`skills/setup-team` 可选）。
5. 在网页端**新建对话**，输入 `@`，从菜单中选择刚才配置的连接器，然后发送类似下面的验收请求：
   > 请调用 `list_team`，只报告可用的 Agent（`available` 状态）与鉴权/白名单检查结果，不要修改任何文件。
6. 验收标准：**能看到真实的 MCP 工具调用记录**，且返回的 `agents` 与 `agents.json` 一致（已安装 CLI 的 `available` 为 `true`）。仅看到模型口头列出的预设名单不能证明连接成功。链路通畅后，再让 Leader 调用 `list_dir` 浏览白名单工作区确认可读。

---

## 3. Agent 必须遵守的红线

- **严禁泄露/提交敏感文件**：`secret.txt`、`runtime.json`、`agents.json`、`start-leader.ps1`、`start-leader.local.ps1`、`.env`、`jobs/`、`.tmp/` 一律不得 `git add` 或提交，也不得在聊天日志、总结或截图中打印明文密钥或完整本机路径。
- **默认只读**：保持 `WLM_ALLOW_WRITE=0`；未经用户明确同意，不得自动开启写权限（`WLM_ALLOW_WRITE=1`），不得把整个磁盘根目录、系统目录或用户主目录放进 `WLM_ALLOWED_ROOTS`。
- **不替用户做接入决定**：Step 3 的 3 项配置必须由用户确认；白名单、隧道方案与鉴权模式都以用户答复为准。
- **改代码后必须验证**：若需要二次开发修改 `server.py`，改完必须重新运行 `python -m py_compile server.py` 和 `python smoke_test.py`（使用 `.venv` 里的 Python），两者退出码都应为 0。
- **不要伪造验收结果**：只有实际看到 MCP 工具调用返回才算验收通过，不要凭空声称服务已连通。
- **安全提示要准确**：`path` 模式（URL 路径携带密钥）只适合网页端连接器不支持自定义请求头时的兼容兜底，需配合「用完即关隧道、默认只读、单目录白名单、定期轮换 `secret.txt`」，详见 `SECURITY.md`。
