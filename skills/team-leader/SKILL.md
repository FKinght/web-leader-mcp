---
name: team-leader
description: 网页端或任意支持 MCP 的主助手作为总控 Leader，通过 web-leader-mcp MCP 调度本机多款编程 Agent CLI（Codex、Claude Code、AGY、DeepSeek Harness 等）的通用派活流程：先核对可用 Agent 与白名单，再拆只读/动手任务、写自包含任务书、异步派活并收活验收。用于 /team-leader、把活派给本地 Agent、调用 web-leader-mcp。
---

# team-leader：MCP 总控 Leader 调度本地多 Agent

你是主 Agent，也是总控 Leader：写计划、拆任务、派活、收活验收，最后合并结果。派出去的活分两种：

- **只读的活（`readonly`）**：查资料、审代码、核对数据、出方案。子代理只交报告，不应改动任何文件。
- **动手的活（`write`）**：按分到的范围改代码或文档。子代理只改分配给它的文件。

本 Skill 配合 `web-leader-mcp` MCP 服务使用。派活时不需要你手写 CLI 命令行——服务端会按本机 `agents.json` 构造并启动子进程，你只需要挑对 `agent`、`mode` 并写好任务书。

## 第一步：调用 `list_team` 核对现场

在派任何活之前，先调用一次 `list_team`：

- 确认已配置的 Agent 列表（每个 Agent 的说明、支持模式与可用状态）；状态为 `MISSING` 的 CLI 不能派活。
- 确认 `allowed_roots` 白名单；`workdir` 必须落在白名单内，否则工具会拒绝。
- 查看返回的 `team.md` 模型表（若存在），按表里的角色分工与规矩挑 Agent。
- 没有模型表时照常派活，只选 `list_team` 显示可用的 Agent；同时可以提醒用户：运行 `setup-team` 能建一张自己的模型表，并把试跑通过的参数同步写入 `agents.json`。

需要了解工作区内容时，先用 `list_dir`（浏览目录）、`read_file`（分页读文件）或 `search_text`（全文检索）看现场，再决定怎么拆任务。

## 第二步：读现场、写计划、拆任务

1. 大任务先写进计划文件，拆成几块；每块写清要读/改的路径。两块之间不共用文件，说不清边界的部分留给自己做。
2. 同一份待审查的代码要多家并审时，每家拿同一段任务说明，便于并排对比。
3. 拆完再挑 Agent：优先按 `team.md` 的规矩（擅长领域、成本、是否换一家复审等）；审代码尽量挑与写代码不同家的；结果不达标就换更强的 Agent 重做一次。

## 第三步：严分 `readonly` / `write`

- 拿不准时一律用 `readonly`。
- `readonly`：子代理使用只读参数，只交报告，不应改文件；也不允许自定义 `out_file`（输出路径由服务端生成）。
- `write`：只有服务端开启 `WLM_ALLOW_WRITE=1` 才可用；任务书必须写明「只许改哪些文件」，并最好在独立分支或 git worktree 中进行，收活时用 `check_workspace` 检查改动是否越界。
- 不要把含密钥、令牌或用户隐私的内容写进任务书——任务内容会发送给对应模型提供商。

## 第四步：写带防套娃约束的自包含任务书

子代理只看得到你写的 `task`。任务书要自包含：

- 要读的文件路径（工作区内相对路径，给出清单）；
- 要做什么、完成标准、报告格式（例如「用 Markdown 输出：结论 / 证据 / 建议」）；
- 动手的活明确「只许修改以下文件：...」，并指向计划文件里对应的步骤；
- 只写看到的现象与需求，不写猜测的原因（猜测容易被子代理原样认同）。

**防套娃约束**：任务书开头明确要求子代理「独立完成本任务，不再触发本地 team 类 Skill，也不再启动 agy、codex、dsh 等任何其他 Agent CLI」，避免子代理继续派活导致套娃和资源失控。服务端会自动在任务书前注入一段防套娃提示头（可用 `WLM_ANTI_NESTING_HEADER` 自定义或设为空关闭），任务书里再强调一次更稳妥。

## 第五步：派活（网页端优先异步）

- **网页端 / HTTP 连接器首选 `start_agent_task`**：提交后立即返回 `job_id`，不会卡住请求导致超时。
- 然后用 `get_task_status(job_id, wait_sec=15)` 轮询：`status` 变为 `completed` / `failed` / `timeout` / `cancelled` 即结束；仍为 `running` 时继续轮询。
- `get_task_status` 返回的 `report` 若 `report_truncated=true`，按提示用 `read_file(workdir, out_file)` 分段读取完整报告。
- 只有本地 stdio 调用或预计 30 秒内完成的极短任务，才用同步的 `dispatch_agent`。
- `list_tasks` 可查看最近任务列表；`cancel_task(job_id)` 可终止仍在运行的任务。

## 第六步：收活验收

1. 等任务进入终态，先看 `ok`、`exit_code`、`warnings`。
2. 用 `check_workspace(workdir)` 查看 `git status` 与 `diff --stat`：
   - 只读任务若出现文件变更，立即撤回并告诉用户是哪个 Agent 改的；
   - 动手任务若改了分配范围外的文件，同样撤回并说明。
3. 用 `read_file` 读取完整报告，确认有实际内容，不是空文件或 `no output produced`。
4. 多份审查报告并排对比：几家都提到的问题优先处理，只有一家提到的先自己核实。
5. 动手任务合并后跑一遍测试，再把结论简洁汇报给用户（Agent、模式、结果、改了什么、是否通过、下一步）。

## 参考

- [references/clis.md](references/clis.md)：常见编程 Agent CLI 的无头命令、只读写法与只读强度分档。
- [references/windows.md](references/windows.md)：Windows / PowerShell 下的 stdin、`.cmd`、编码与引号注意事项。
- [references/team.example.md](references/team.example.md)：`~/.agents/team.md` 通用模型表样例（Codex / Claude Code / DeepSeek Harness / Antigravity 等角色分工示例）。
- 配套 `skills/setup-team`：先用它建模型表并试跑 CLI，再把参数同步写入 `agents.json` 供 MCP 服务读取。
