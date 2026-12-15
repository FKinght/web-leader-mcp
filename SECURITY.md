# 安全策略（Security Policy）

`web-leader-mcp` 是一个本地 MCP 服务：它替支持 MCP 的主助手（Leader AI）读取工作区、派活给本机已安装的编程 Agent CLI（Codex、Claude Code、AGY、DSH 等），并保存任务记录与报告。请在使用和部署前完整阅读本文件。

## 支持的版本

仅对默认分支的最新提交提供安全修复。旧版本的补丁需要自行回合到当前分支。

## 漏洞反馈

- **请优先使用 GitHub 的私密漏洞报告（Security Advisories / Private vulnerability reporting）**，不要直接在公开 Issue 中披露未修复的漏洞细节。
- 如果仓库未开启私密报告，请开一个**不含敏感细节**的公开 Issue，说明需要私下联系，维护者会给出后续渠道。
- 报告中请包含：受影响的文件或工具、复现步骤、影响范围（例如能否读写工作区外文件、能否越权执行命令）、以及建议的修复方向。
- 请**不要**在报告、Issue、截图或日志中附带真实密钥、`secret.txt`、`runtime.json`、私人工作区路径或完整本机用户名目录。

## 威胁模型

### 1. 目录白名单不等于操作系统沙箱

- `WLM_ALLOWED_ROOTS` 只约束本 MCP 服务自身的工具（`list_dir`、`read_file`、`search_text`、`write_file` 等）和子 Agent 的工作目录，**不是操作系统级沙箱**。
- 子 Agent CLI 以启动本服务时的同一系统账户运行，拥有该账户的全部权限，可能读取其自身权限可达的任意路径、访问网络或执行命令。
- 各 CLI 的「只读」能力分不同等级（系统级 / 工具级 / 不严格 / 没有），详见 `skills/team-leader/references/clis.md`。只读不等于物理隔离。
- 建议：
  - 只对隔离账户、专用工作区、不含敏感信息的数据启用；
  - 不要把服务目录、用户主目录、系统目录（Windows 的 `C:\Windows`、`C:\Program Files` 等，POSIX 的 `/etc`、`/usr` 等）加入白名单；
  - 需要强隔离时，使用独立系统账户、容器或虚拟机。

### 2. 默认只读策略

- `mode="readonly"` 是推荐模式；`write` 模式与 `write_file` 默认关闭，只有设置 `WLM_ALLOW_WRITE=1` 才开启。
- 即使 `WLM_ALLOW_WRITE` 未开启，`readonly` 任务仍会在目标工作区的 `.tmp/` 生成任务文件与报告，并在服务目录的 `jobs/` 写入任务记录；任务内容也会发送到对应模型提供商。
- `readonly` 模式不代表零写入：服务端自身的临时文件仍会生成，但 `readonly` 任务不允许调用方自定义 `out_file`，以免覆盖工作区已有文件。
- 不要把工作区直接设为服务仓库目录，避免任务文件与报告污染服务自身文件。

### 3. HTTP 鉴权与公网暴露

- HTTP 传输**仅允许监听 `127.0.0.1`**，不提供公网监听参数。
- HTTP 模式必须携带鉴权密钥。密钥来源优先取 `WLM_SECRET` 环境变量，否则自动生成并保存到仓库目录的 `secret.txt`。
- `WLM_AUTH_MODE` 支持三种模式：
  - `header`（默认）：固定路径 `/mcp`，请求必须带 `Authorization: Bearer <secret>` 或 `X-WLM-Token: <secret>`；
  - `path`：路径 `/mcp/<secret>`，仅用于不支持自定义请求头的网页端连接器；
  - `both`：同时接受请求头鉴权与路径密钥。
- 密钥应使用足够长度（建议 ≥16 位）的随机字符串；`path` / `both` 模式下只使用 URL 安全字符。启动日志不会打印密钥明文。
- `runtime.json` 只记录运行时连接信息（如 pid、host、port、鉴权模式等），不写入明文密钥，但仍属本机运行信息，不要上传或分享。
- **先了解你的网页端连接器能做什么**：部分网页端 MCP 连接器只能填写一个 URL，无法处理第三方 OAuth 登录页（例如 Cloudflare Access 的浏览器登录跳转），也不支持交互式 Basic Auth 或自定义认证对话框；能处理自定义请求头的连接器则可以直接在第一层完成鉴权。请勿假设「隧道控制台里配了登录页」就等于网页端连接器能用。
- **务实的分层安全建议**：
  1. **网页端支持自定义请求头时，务必使用默认的 `WLM_AUTH_MODE=header`**：固定路径 `/mcp`，通过 `Authorization: Bearer <secret>` 或 `X-WLM-Token` 传递密钥；隧道控制台或网关层若支持 IP 白名单、TLS 与速率限制，可一并叠加。
  2. **网页端仅支持填写单个 URL 时，才退回 `WLM_AUTH_MODE=path`**（`/mcp/<高熵随机密钥>`）。此时 URL 路径本身就携带密钥，必须叠加以下防线来补偿：
     - **用完即关隧道（按需启停）**：只在需要网页端派活时临时开启隧道，任务结束后立即关闭，尽量缩短暴露窗口；
     - **默认保持 `WLM_ALLOW_WRITE=0`**：不要为了方便长期打开写权限；
     - **只把单个干净的项目目录放进 `WLM_ALLOWED_ROOTS`**：不放系统目录、用户主目录、整个磁盘根目录或服务自身仓库目录；
     - **定期轮换 `secret.txt`**：删除旧的 `secret.txt` 后重启服务即可生成新密钥，并同步更新连接器 URL。
  3. **若网关或客户端支持，额外叠加防线**：IP 白名单、TLS（必须 HTTPS）与速率限制。
- 不要单独依赖 URL 路径密钥（`path` 模式）暴露到公网：路径可能出现在隧道/代理访问日志、浏览器历史、错误日志和截图中。
- 分享截图或日志前，请遮盖连接地址、密钥及本机路径。

### 4. 严禁泄露的敏感文件与信息

以下内容属于私密凭据或含本机信息，**不要提交到 Git、不要发给他人，也不要贴到公开渠道**：

- `secret.txt`：自动生成的 HTTP 访问密钥（已被 `.gitignore` 忽略）；
- `runtime.json`：运行时连接信息（已被 `.gitignore` 忽略）；
- `jobs/`：任务记录，包含提示词与工作区路径；
- `.tmp/`：工作区内的任务说明、报告与中间产物；
- `.env` / `.env.local`：本地环境变量；
- `agents.json`：本机 Agent 配置（含本机路径与模型信息）；
- `start-leader.ps1` / `start-leader.local.ps1`：用户本地启动脚本，含个人白名单目录与隧道域名等本机信息（模板 `start-leader.example.ps1` 已脱敏，可正常提交）；
- `~/.agents/team.md`：模型表，可能包含用户偏好与本机 CLI 用法。

另请注意：`list_team` 会返回本机路径、CLI 可用状态和 `team.md` 内容。默认配置下，服务会尽量精简对外返回的本机绝对路径；需要完整路径排查问题时再设置 `WLM_EXPOSE_LOCAL_PATHS=1`。

### 5. 其他已知边界

- 读取类工具受 `WLM_MAX_READ_BYTES` 限制，单个文件过大时会被拒绝或截断。
- 工作区内的符号链接、目录联接（junction）在目录浏览与文本检索时会被跳过，避免指向白名单之外。
- 子 Agent 进程的环境变量会显式剔除本服务的敏感配置（如密钥、白名单、鉴权模式等），但子 Agent 仍可能继承用户自身环境中的 API Key 等变量，请在本机侧做好最小权限配置。
- 任务记录（`jobs/`）与 `.tmp/` 产物不会自动永久保留策略，请按需手动清理，避免敏感提示词长期驻留。

## 依赖与供应链

- 依赖保持在 `requirements.txt` 中，升级前会重新运行 `smoke_test.py`。
- 本项目的初始化与派活命令参数完全来自你本地的 `agents.json`（参考 `agents.example.json`），请只填写你信任的 CLI 与参数。

## 许可

本项目采用 [MIT License](LICENSE)。上游致谢见 [NOTICE.txt](NOTICE.txt)。
