# team 模型表样例（通用脱敏版）

复制为 `~/.agents/team.md` 后，按本机实际安装的 CLI、可用模型与付费方式修改。`web-leader-mcp` 的 `list_team` 会读取该文件（可用 `WLM_TEAM_FILE` 改路径）；真正启动子进程的参数以仓库根目录的 `agents.json` 为准。

说明：

- 下表的模型名、付费方式和擅长项均为占位示例，请替换为本机可用的真实模型与实际情况。
- 「只读命令」「动手命令」展示通用写法；Windows / PowerShell 下请按 [windows.md](windows.md) 调整 stdin、`.cmd` 与引号。
- 删掉一行，派活时就不再考虑该模型；改完后可重跑 `/setup-team` 更新，并同步 `agents.json`。

| 角色 | 代表工具 / CLI | 模型占位 | 怎么付钱 | 擅长 | 不适合 | 只读命令 | 动手命令 |
|---|---|---|---|---|---|---|---|
| 写码主力 | Codex CLI (`codex`) | `<codex-模型>` | 订阅或 API 按量 | 结构化改动、补丁实现、跑测试 | 需要浏览实时社交信息的任务 | `codex exec -m <模型> -s read-only --ignore-rules -o "$OUT" "<任务>" </dev/null` | `codex exec -m <模型> -s workspace-write -o "$OUT" "<任务>" </dev/null` |
| 第二意见审阅 | Claude Code (`claude`) | `<claude-模型>` | 订阅或 API 按量 | 代码审阅、长文分析、边界条件检查 | 跨模型路由 | `claude -p --permission-mode plan "<任务>" </dev/null > "$OUT"` | `claude -p --permission-mode acceptEdits "<任务>" </dev/null > "$OUT"` |
| 通用探索与调研 | Antigravity (`agy`) | `<agy-模型>` | 本地登录账号（免费或订阅） | 多文件探索、方案调研、前端原型 | 无头下读取工作区外文件需加 `--add-dir` | `agy --mode plan -p "<任务>"` | `agy --mode auto -p "<任务>"` |
| 长上下文与批量整理 | DeepSeek Harness (`dsh`) | `<dsh-模型>`（在 profile 配置里选） | 订阅或 API 按量 | 长上下文阅读、批量文档整理 | 需要强交互界面的任务 | `dsh --profile headless --permission-mode read-only --approval-policy never "<任务>"` | `dsh --profile headless --permission-mode workspace-write --approval-policy never "<任务>"` |

## 派活规矩（示例，按需保留或改写）

- 改代码的活优先派给「写码主力」，完成后换另一家做只读复审。
- 用户能直接看到的页面、文档和文案，质量要求优先于速度。
- 只读审代码时，挑与写代码不同家的模型（第二意见）。
- 交回结果不达标或内容明显缺失时，换更强或更合适的模型重做一次。
- 需要动手的活先确认服务端 `WLM_ALLOW_WRITE=1`，并在任务书里写明只许修改的文件清单。
- 任务书里一律写明防套娃约束：不得再触发 team 类 Skill，不得再启动其他 Agent CLI。

## 与 agents.json 的关系

- `team.md`：给 Leader 和模型看的「选谁、怎么分工、有什么规矩」说明表。
- `agents.json`：给 `web-leader-mcp` MCP 服务读取的机器配置（命令、Windows 下的 `.cmd` 入口、输入/输出方式、只读与写模式参数、模型名等），格式参考仓库根目录的 `agents.example.json`。
