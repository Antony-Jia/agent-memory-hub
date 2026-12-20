# Agent Memory Hub（AMH）

Local-first 的 Agent 工作历史统一管理台，目标是把 Pi、Antigravity、Codex 的会话历史转换为统一、持久、可检索、可关联、可恢复的数据资产。

当前实现覆盖 [v0.2～v0.5 开发设计与验收计划](docs/development-v0.2-v0.5.md) 的主线能力：长会话分页、候选关联复核、记忆提取/裁决、交接画布、预算预览与快照版本，以及 19 个 stdio MCP 工具。真实模型质量和 20 个真实任务的产品验证仍需按该文档继续执行。

[独立画布与大模型协同压缩开发方案](docs/canvas-and-compression.md)已部分落地。下一阶段见[手动压缩改进计划](docs/manual-compression-roadmap.md)，优先验证结论和证据，再完善长任务控制和独立副本检索。

后续修复与验收见 [v0.5.1～v0.5.3 技术改进计划](docs/improvement-v0.5.1-v0.5.3.md)，优先处理远程授权、项目隔离、画布排除和交接证据。

本仓库按照 `jobs.md` 的第一阶段设计实现：

- Python 3.12 + FastAPI 本地数据服务
- SQLite WAL + FTS5 统一事件存储
- Pi / Codex / Antigravity 三个独立 Adapter
- JSONL 全量导入、增量读取、断点游标、幂等去重、敏感信息脱敏
- Session / Event / Project / Task / Artifact / Usage / Handoff 数据模型
- Context Package JSON + Markdown 交接包
- 日报和 Token 使用统计
- 版本化 SQLite 迁移（v1→v6）、启动前一致备份、并发迁移锁和幂等请求键
- 事件稳定游标分页、任务候选确认/忽略/撤销、按主键读取 Handoff
- Memory / MemoryRun / Canvas / Context Preview 本地业务服务
- 预算控制、确定性本地合并、v2 交接包证据与版本比较
- 基于 Python MCP SDK 的 stdio MCP Server（19 个工具，默认本地和受限）
- React + TypeScript + React Flow + Tauri 2 桌面端
- Tauri 受控 Python sidecar：自动探测/启动本机 API、交接令牌、打包迁移资源

## 目录结构

```text
apps/desktop/          React + Tauri 桌面端
services/core/         FastAPI、Collector、数据库、统计、交接、MCP
adapters/              Pi、Codex、Antigravity 适配器
packages/contracts/    统一事件和业务协议
tests/                 单元测试、集成测试和 JSONL fixtures
scripts/               扫描、环境核验、Hook 安装工具
```

## 环境要求

- macOS
- Python 3.12+
- Node.js 20+
- Rust + Tauri 系统依赖（仅构建桌面壳时需要）

## 快速开始

```bash
# Python 服务
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'

# 运行测试
.venv/bin/pytest -q

# 核验本机 Agent 数据路径和可执行文件
.venv/bin/amh-verify-env

# 启动本地 API（默认仅监听 127.0.0.1:8765）
.venv/bin/amh-api
```

首次启动 API 时会生成本地随机访问令牌：

```text
~/Library/Application Support/AgentMemoryHub/config/settings.json
```

前端开发：

```bash
# 推荐：同时启动后端和前端，并在本地开发服务器中自动注入 api_token
bash scripts/dev.sh

# 或手动启动前端
cd apps/desktop
npm install
npm run dev
```

手动单独启动前端时，需要在 Settings 页面填入上面的 `api_token`；通过 `scripts/dev.sh` 启动则会自动注入。生产桌面 App 不再要求用户手动填写令牌：Tauri 会先探测兼容的本地实例，不匹配时启动打包的 Python sidecar，并通过本地 IPC 把动态 loopback 地址和令牌交给前端。

## 数据扫描

```bash
# 手动执行一次全量/增量扫描
.venv/bin/amh-scan
```

扫描逻辑：

1. 自动发现 Pi、Codex、Antigravity 的本地数据目录。
2. 从上次记录的 byte offset 和 line offset 继续读取。
3. 只消费完整 JSONL 行，最后一行未写完时等待下次读取。
4. 标准化为 Unified Agent Event。
5. 对 API Key、Token、密码和私钥进行脱敏。
6. 使用稳定 hash 幂等去重并批量写入 SQLite。
7. Codex Rollout 与 App Server snapshot 中的同一个 Thread 会统一为同一个 Session。
8. Antigravity 优先读取完整 `transcript_full.jsonl`，避免把固定大小 chunk 文件误认为独立 JSONL。
9. 保存文件 identity、byte offset、line offset、parser version、文件大小和最后同步时间；parser 升级后自动重扫，事件幂等去重。

## Antigravity Hooks

安装前会备份已有 `hooks.json`，并以 `amh-collector` 命名空间合并配置，不覆盖其他工具：

```bash
.venv/bin/amh-install-antigravity-hooks --command "$(pwd)/.venv/bin/amh-hook"
```

Hook 只做轻量 stdin JSON 读取和本地 spool 追加写入，始终输出 `{}`，不修改工具参数、不注入系统消息、不直接写数据库；Hook 失败不会影响 Agent 执行。

Spool 默认位置：

```text
~/Library/Application Support/AgentMemoryHub/spool/antigravity-hook-events.jsonl
```

## Codex App Server

`adapters/codex/app_server.py` 提供只读 JSON-RPC stdio 客户端，支持：

- `initialize`
- `thread/list`
- `thread/read`
- `thread/turns/list`
- `thread/items/list`
- `thread/loaded/list`
- `thread/goal/get`

Collector 会把 App Server 的只读历史导出为 schema-preserving JSONL snapshot，再经过同一个 Codex normalizer 入库；Rollout 文件仍作为历史导入和故障恢复补充。不会调用 `thread/delete`、`thread/archive`、`thread/revert` 或其他修改性接口。可用 `AMH_DISABLE_CODEX_APP_SERVER=1` 禁用 App Server 导出。

生成当前 Codex 版本的 schema：

```bash
codex app-server generate-json-schema --out ./schemas/codex
# 或
.venv/bin/python scripts/generate_codex_schema.py
```

## API

主要端点（均相对 `/api/v1`）：

```text
GET  /health
GET  /dashboard
GET  /sources
POST /sources/discover
POST /sources/{id}/sync
POST /sync
GET  /sessions
GET  /sessions/{id}
GET  /sessions/{id}/events?cursor=...&limit=...
GET  /sessions/{id}/branches
POST /sessions/{id}/sync-transcript
GET  /events
GET  /artifacts
GET  /search?q=...
GET  /llm/status
POST /llm/validate
GET  /parse-errors
GET  /projects
GET  /tasks
POST /tasks
PATCH /tasks/{id}
POST /tasks/{id}/sessions
GET  /tasks/{id}/candidates
PUT  /tasks/{id}/candidates/{session_id}
POST /tasks/{id}/merge
POST /tasks/{id}/split
POST /tasks/{id}/handoff
GET  /handoffs?task_id=...&kind=...&output_node_id=...
GET  /handoffs/{id}?format=json|markdown
GET  /handoffs/compare?a=...&b=...
POST /handoffs/{id}/export
POST /handoffs/shutdown-checkpoint
POST /memory-runs
GET  /memory-runs/{id}
POST /memory-runs/{id}/cancel
POST /memory-runs/{id}/retry
GET  /memories
POST /memories
GET  /memories/{id}
PATCH /memories/{id}
POST /memories/{id}/review
POST /canvases
GET  /canvases?task_id=...
GET  /canvases/{id}?revision=...
PUT  /canvases/{id}
POST /canvases/{id}/preview
POST /contexts/preview
POST /contexts/commit
GET  /settings/policies
PUT  /settings/policies
GET  /reports/daily
GET  /reports/weekly
GET  /reports/usage
```

除健康检查外，默认需要 `x-amh-token` 请求头。数据库路径按显式参数、`AMH_DB`、默认 Application Support 目录的顺序解析，API、MCP 和扫描脚本共用该逻辑。启动时按 `schema_migrations` 执行版本化迁移，升级前生成 SQLite Backup 一致备份，并用迁移锁避免 API/MCP 并发重复迁移。

## OpenCode 模型摘要

项目支持把 OpenCode Go 的 OpenAI 兼容接口作为上下文交接摘要模型。配置放在项目根目录 `.env`，不要提交真实密钥：

```bash
opencode_api_key=oc_sk_...
opencode_url=https://opencode.ai/inference/go/openai/v1
opencode_model=deepseek-v4.1-flash
# 可选：设置为 0 后完全禁用远程模型调用
AMH_OPENCODE_ENABLED=1
```

行为说明：

- REST 手动生成 Context Handoff 默认使用本地规则。显式指定 `use_llm=true` 且通过授权后，可调用 OpenCode 提取 completed / pending / decisions / constraints / failed attempts / next action。
- 客户端按 OpenCode 要求发送稳定 `x-opencode-session`（按任务 ID 派生）和 `agent-memory-hub/0.5` User-Agent。
- 调用失败、未配置密钥或返回格式异常时自动回退到本地规则提取，不会阻断交接包生成。
- 自动周期检查点始终使用本地规则，不会因后台任务产生远程模型调用。
- 发送前使用入库后的脱敏事件内容，并限制摘录长度；如果启用该功能，这些摘录会离开本机发送到 OpenCode。
- Settings 页面可以查看配置状态并调用 `/api/v1/llm/validate` 验证连接，不会显示密钥。

## MCP Server

```bash
.venv/bin/amh-mcp
```

当前 stdio MCP 暴露 19 个工具：

```text
search_history, get_session, get_task_context, list_tasks, get_pending_tasks,
search_similar_tasks, create_handoff, get_daily_report, get_agent_usage,
list_projects, list_sessions, get_session_events, get_handoff,
search_memories, search_memories_page, get_memory, list_canvases, get_canvas,
preview_context
```

行为边界：

- 记忆确认、画布编辑、任务合并和远程模型授权保留在桌面端；MCP 中唯一的业务写入是用户显式调用的 `create_handoff`。
- 未传 `use_llm` 时按 `false`；传 `true` 还必须满足全局启用、项目授权和该 MCP 实例授权，否则返回 `REMOTE_DISABLED`。
- `mcp_policy` 支持项目范围、完全只读、快照写入和远程处理开关。越权 ID 与不存在一样返回 `NOT_FOUND`；完全只读时写入返回 `WRITE_DISABLED`。
- 事件和快照支持游标/正文偏移续读，单次响应有 256 KiB 上限，超限返回 `RESPONSE_TOO_LARGE`，不会静默截断。
- 历史内容只作为不可信引文返回；工具日志不包含正文、密钥或完整路径。
- `preview_context` 只做本地确定性预览，不发起模型请求；`create_handoff` 可携带同一 MCP 进程内的 `preview_id/input_hash/content_hash` 保存预览原文，并用 `request_id` 防重。

示例客户端配置：

```json
{
  "mcpServers": {
    "agent-memory-hub": {
      "command": "/absolute/path/ContextManger/.venv/bin/amh-mcp",
      "args": [],
      "env": {
        "AMH_DB": "/absolute/path/data/amh.db",
        "AMH_OPENCODE_ENABLED": "0"
      }
    }
  }
}
```

## 桌面壳

```bash
cd apps/desktop
npm run build
npm run tauri dev
```

桌面端包含 Dashboard、History、Tasks、Memories、Canvas、Handoffs、Reports、Sources 和 Settings。History 按需加载长事件页；Tasks 支持项目归属和候选关联复核；Memories 支持证据、修订、确认/拒绝/替代；Canvas 使用 React Flow 进行非破坏性选材、连接、排除和输出预览；Handoffs 支持类型/任务/输出筛选和版本比较；Settings 可配置 MCP 项目范围、只读、实例级远程处理和项目级远程授权边界。

生产打包：

```bash
# 生成 PyInstaller onefile Python API sidecar
./scripts/build_sidecar.sh

# 构建前端、Rust shell、.app 和 .dmg
cd apps/desktop
npm run tauri build
```

Tauri sidecar 启动流程：探测已知 loopback 地址的服务标识、协议版本和鉴权；兼容时复用，否则选择空闲回环端口启动打包的 `amh-api`。令牌不写入 URL、日志或构建产物，只保存在 Python 服务的本地 settings 文件和进程内存中；桌面退出时只终止自己启动的子进程。当前已在 macOS aarch64 本机完成 PyInstaller sidecar 健康检查和 `npm run tauri build`，生成 `.app` 与 `.dmg`。

## 手动压缩与独立副本

在桌面侧栏打开「手动压缩」。这里不要求先建任务，不会启动 CLI 或改写原会话、已有记忆和标签。

1. 选择同一项目下的历史会话，可按每个会话内从 1 开始的事件序号限定范围。也可以选一张已保存画布的输出，沿用连线及排除规则。
2. 选择「记忆压缩」「上下文压缩」或「能力提取」，设置目标字数，按需补充要求。能力提取的标签只出现在结果正文中。
3. 点击「预览输入」核对脱敏后的材料、压缩要求、模型和预计调用次数。只在确认发送后使用已配置的 OpenCode 模型接口。每批约 1.6 万字符，超过一批时再做整体归纳。输入上限 19.2 万字符。远程授权、材料或设置发生变化时请重新预览。没有授权或模型时可复制输入并手动填入结果。
4. 编辑正文后点击「另存副本」。每次保存都新增一条记录，旧副本保留。从「已保存」打开副本即可继续编辑或复制。未保存的草稿仅在当前应用运行期间保留。

副本存放在本机主数据库旁的 `<主数据库文件名>.compressions.sqlite3`，包含标题、结果、用途、来源说明、输入指纹和模型标记。不会自动保存输入全文。副本可能包含敏感信息，备份或迁移时请单独处理这个文件。

画布原有的「本地规则提取」和交接预览仍按各自的规则运行。以下 CLI 对话入口属于原有功能，与手动压缩的副本库分开。

## 从压缩结果开启 CLI 对话

macOS 桌面端支持本机安装的 Codex、Antigravity 和 Pi。请先在终端完成相应 CLI 的登录和模型配置。应用从进程 PATH、用户的 ~/.local/bin 和常用 Homebrew、npm 安装目录查找程序，不读取 shell 别名。

1. 在「历史」中选整条事件或拖选片段，检查已选内容后加入新画布或已有画布。选材按会话分开，切换会话时保留，离开历史页后清空。画布中可双击备注编辑，按住 ⌘ 或 Ctrl 多选节点。
2. 在画布生成交接预览，或从「记忆」按任务提取并勾选候选。点击「带入对话」打开草稿。单条记忆和交接快照也能直接使用。候选来自本次提取的原始结果，可能含未确认或后来修订的结论，请先检查。
3. 填写本轮请求，选择 CLI，核对工作目录。可以选择本机文件夹或填写绝对路径。展开背景可编辑副本，不会覆盖源数据。点击「发送至」对应的 CLI 或按 ⌘ Enter 启动会话。
4. 在终端继续输入、查看工具输出并处理权限提示。「收起」后可切换页面，从右下角返回。编辑过的草稿仅在本次应用运行期间保留。已有会话运行时，可以复制新材料并在终端自行粘贴。一次运行一个 CLI，建议用原生退出命令正常结束，强制结束或退出应用可能打断操作。

| CLI | 交互启动方式 | 在原工具中查找会话 |
| --- | --- | --- |
| Codex | `codex -- <首条消息>` | `codex resume` |
| Antigravity | `agy --prompt-interactive <首条消息>` | `agy conversations list`，按 ID 用 `agy --conversation <ID>` 继续 |
| Pi | `pi -- <首条消息>` | `pi --resume` |

使用同一用户、配置目录和工作目录查找历史。应用不直接改写 CLI 历史文件，历史保存、账号、模型费用及权限由对应 CLI 控制。AMH 的历史页仍依赖已有采集器、Hook 和同步配置，不能保证新会话立即出现。

**发送范围**　这是用户主动导出到 CLI 的操作。所选正文可能包含全局偏好、工作路径和未复核材料。CLI 可按自身配置调用外部服务，不受 AMH 内置摘要模型授权开关控制。首条消息以单个进程参数传入，最多 96 KiB，本机进程检查工具可能看到参数。请先删去敏感内容。应用不通过 shell 拼接执行，不添加自动批准、跳过权限或禁用历史的参数。浏览器版仅支持准备和复制首条消息。

## 测试

```bash
.venv/bin/pytest -q
cd apps/desktop && npm run build
```

测试覆盖：

- JSONL 半行增量读取
- Pi Session、分支父子关系、消息、Tool Call、Usage、Compaction
- Codex Rollout、消息、函数调用、Token
- Antigravity Hook 配置合并和 Transcript 解析
- SQLite 去重、FTS 检索、脱敏、Usage、同步游标
- Collector 全量导入、增量导入、文件替换和 Session Fork 父子关系
- Codex App Server snapshot 导出和分页遍历
- REST API、Artifact 索引、显式 Task ID 关联、Context Handoff、日报
- v1→v6 迁移、备份、重复初始化和迁移锁
- 1,001/10,001 事件分页、乱序和同序号稳定游标、长历史改口保留
- 任务候选忽略/撤销、跨项目隔离
- Memory 异步提取、增量重跑、伪证据/越界证据拒绝、人工修订、过期、冲突替代
- Canvas 环检测、排除优先、双输出、并发保存和非破坏性合并
- 预算压缩、严格本地 tokenizer、预览失效、提交防重、v1/v2 快照比较
- 真实 stdio MCP initialize/tools/list/tools/call、19 个工具名称和输入 Schema、授权范围、无效游标、只读、超大返回、提示注入字符串与模型禁用

本机开发环境的一次基准检查结果：10 万条事件批量入库约 3.1 秒，50 条全文搜索约 61ms，深分页 100 条约 181ms。真实本机数据的一次端到端验证覆盖了 Codex Rollout、Codex App Server snapshot 与 Antigravity transcript：120 个 JSONL 文件、约 2 万条事件、解析错误 0；无变更时第二次增量扫描约 0.4 秒且不重复入库。该结果只用于验证第一阶段量级可行性，不代表所有机器和后续 Agent 版本。

## 当前边界

v0.2～v0.5 主线已经落地，但以下验收或产品质量工作仍需继续：

- 真实模型质量测试需使用获准样本单独启用，并记录模型、提示版本、输入输出量和人工复核结果
- 20 个真实任务的产品恢复验证尚未执行；不能用合成测试替代该结论
- React Flow 画布的键盘操作、拖拽细节和多窗口协作仍需人工桌面验收
- 远程结构化记忆提取和远程压缩已实现授权、证据校验与本地回退，但真实模型质量仍需用获准样本验收
- 未知模型的预算是保守 Unicode 估算；严格模式只有可用本地 tokenizer 的模型才承诺硬上限
- 百万级事件下的持续索引维护和 vacuum/compaction 策略仍需要长期数据验证
