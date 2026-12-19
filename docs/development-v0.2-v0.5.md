# Agent Memory Hub · v0.2～v0.5 开发设计与验收计划

后续设计见[独立画布与大模型协同压缩](canvas-and-compression.md)。本文保留原版本的任务绑定约束，便于对照现有实现。

设计草案 · 2026-12-12 · 基线 v0.1.0 · macOS 首发

承接 [第一阶段技术设计](../jobs.md) 和 [当前运行说明](../README.md)。下文中的接口、表、阈值及发布条件均为开发目标，现有行为单独标注。每一版都要能独立使用、升级和验收。

**核心场景**　用户在 Codex 讨论方案，在 Pi 改变决定，在 Antigravity 验证结果。几天后，新 Agent 只凭任务或项目入口，就能取得当前有效的决定、约束、失败证据和下一步。用户能查到每句话的出处，并决定哪些信息只交接一次。

| 版本 | 用户完成的动作 | 必须交付 | 新增 MCP 工具 |
|---|---|---|---|
| [v0.2](#v02) | 打开应用，找到原话，继续上次工作 | 完整事件读取、候选关联、桌面自启动、快照回读 | 4 个 |
| [v0.3](#v03) | 从相关对话沉淀一条可修订的记忆 | 关联筛选、增量提取、证据、冲突裁决 | 2 个 |
| [v0.4](#v04) | 把三段对话和一条记忆拼成可撤销的交接 | 画布、选段、非破坏性合并、预览 | 2 个 |
| [v0.5](#v05) | 按目标模型预算生成、保存并复用上下文 | 预算控制、压缩、版本比较、跨 Agent 交接 | 1 个 |

开发时先读对应版本，再对照 [MCP 契约](#mcp)、[数据与迁移](#storage) 和 [发布测试](#release)。本轮保留单机 SQLite，复用现有采集器、FastAPI、Tauri、React、OpenCode 客户端与 stdio MCP。暂缓跨设备同步、远程 MCP、自动执行、全库向量化和 Skill 生成。

## 1. 现状与共同约定

| 代码入口 | v0.1 行为 | 对后续开发的影响 |
|---|---|---|
| [SQLiteStore](../services/core/database/store.py) | `session_events` 顺序取前 1,000 条，`merge_tasks` 会转移关联并删除源任务 | 交接必须独立分页。画布不能调用任务合并 |
| [ContextEngine](../services/core/context_engine/engine.py) | 将多个会话依次拼接，模型输入默认取 24,000 字符的首尾，单条最多 700 字符 | 模型可能看不到中段约束和最后改口。需要分段、证据和覆盖统计 |
| [TaskEngine](../services/core/task_engine/engine.py) 与 [桌面 API](../apps/desktop/src/api/client.ts) | 候选主要取决于项目、标题和显式 ID，桌面创建任务只传标题和目标 | 先补项目归属，再增加内容和文件信号 |
| [API](../services/core/api/main.py) 与 [MCP](../services/core/mcp/server.py) | API 支持 `AMH_DB`，MCP 主入口直接取默认路径。部分交接查询只在最近 500 条中查找 | 两端统一解析库路径，快照按主键直接读取 |
| [交接协议](../packages/contracts/handoffs.py) | v1 保存字符串数组、来源会话和 Markdown | 原样保留旧包，新包增加逐条证据和预算清单 |
| [桌面壳](../apps/desktop/src-tauri/src/main.rs) | 生产应用依赖用户另启 Python API 并输入令牌 | 增加受控的服务启动和凭据交接 |

### 数据边界

- **Event** 是脱敏后的来源记录。跨模块引用用 AMH 的 `events.id` 和 `sessions.id`。原生 `source_event_id` 只在对应来源会话中解析，例如 Pi 父子关系。
- **Task** 归组工作。**Memory** 保存带证据、作用域和状态的结论。**Canvas** 保存用户的选材和组合方式。**Handoff** 保存生成当时的结果，后续更新不改写旧正文。
- 一段原话可同时出现在多张画布。移除节点、排除信息和撤销合并都不修改原始会话。对话里的命令、工具输出、恢复命令一律按引用文字处理。
- 本轮画布绑定一个任务和一个项目。跨 Agent 组合优先在同一项目内完成。未归属会话先由用户认领。跨项目复用先通过人工确认的全局偏好实现。
- REST 与 MCP 直接调用同一组 Python 服务，避免实现两套过滤、脱敏、排序和预算逻辑。桌面只通过已鉴权 API 访问数据。新增 REST 路径均相对 `/api/v1`。

<a id="v02"></a>
## 2. v0.2　可靠地找回工作

**交付顺序**　先完成 02-A，02-B 和 02-C 可分别开发。02-D 独立进行，最后使用打包版联测。

### 02-A　完整读取与交接修复

1. 在 Store 增加 `iter_session_events`。每次构建固定一个 SQLite 读快照，按 `(sequence_no, timestamp, id)` 升序分批读取，建议每批 200 条。不同会话的序号不能相互比较。按会话内顺序处理，再按 UTC 时间和稳定 ID 归并各会话结论。
2. 长任务先将批次和来源 ID 写到本地临时工作集，关闭读事务再调用模型。每条事件都有处理结果，记录原始数、去重数、已处理数、过滤数和失败范围。重试使用同一工作集。避免长时间占用 WAL 读事务。
3. 先按用户轮次和话题分段，工具调用与结果配对。超长事件按字符片段拆分，保留原事件 ID 与起止范围。对每段提取决定、约束、待办和失败，最后归并。禁止仅用头尾截取代表整段历史。离线模式逐段走规则，明确区分“未完成”和“完成”。
4. Pi 默认采用活动分支，其他分支可显式选取。缺少父节点、循环或无法判定分支时标记不确定。相互矛盾的决定列为待核对，不能把两个版本同时当成有效指令。v0.3 再接入持久裁决。
5. History 按需分页，支持从搜索命中和证据定位原文。旧 `get_session` 保留默认首屏并增加 `has_more` 和 `next_cursor`。分支视图也移除当前 10,000 条的静默上限。

**复现用例**　创建 1,001 条事件，第 1 条为“决定采用远程搜索”，第 500 条为“必须保留离线能力”，第 1,001 条为“取消远程搜索，改为本地搜索”。现有规则交接仅提取旧决策，现有模型输入也漏掉后两条。验收时检查分段输入确实覆盖三条，离线交接保留离线约束与修订，旧决策只可出现在历史或冲突区。另用两条相同时间、相同序号的记录验证翻页不重不漏。

### 02-B　让相关对话容易被发现

- Tasks 创建与编辑增加项目选择。旧任务只在已有会话全部指向同一项目时给出回填建议。显式 `amh-task:<id>` 仍走现有确定性路径，校验 ID 和项目，跨项目冲突待确认。
- 候选先过滤已关联、已忽略、项目明确不符的会话。按项目分批检索，取消取最近 500 条后再筛选的限制。对未归属会话提供手动入口。
- 首版评分建议为项目一致 0.25、标题与用户目标相似度 0.30、修改文件重叠 0.25、近期用户消息命中 0.15、时间接近 0.05。各项先归一到 0～1，缺失计零。中文用字二元组相似度，文件集合用交并比，排除生成目录。初始推荐阈值 0.45，显示前三项理由和命中片段。分数仅用于排序。
- 用户可以确认、忽略、撤销误关联。忽略结果按任务和会话持久化。只因同仓库不自动关联。v0.3 的模型只对用户选定的候选提取记忆。

### 02-C　API 与 MCP 取回同一份数据

| 接口 | 变更 |
|---|---|
| `GET /sessions/{id}/events` | 新增游标分页，支持 `cursor`、`limit`、首次定位用的 `around_event_id` |
| `GET /sessions/{id}`、`GET /sessions/{id}/branches` | 返回覆盖状态，分支大图仅加载结构和必要摘要 |
| `PATCH /tasks/{id}`、`GET /tasks/{id}/candidates` | 支持项目归属、分页和候选理由，保留原有状态更新 |
| `PUT /tasks/{id}/candidates/{session_id}` | `action=link/ignore/reset`，只撤销本次建立的人工关联，不删除显式关联 |
| `GET /handoffs/{id}` | 按 ID 读取，支持 `format=json/markdown`。静态 `/handoffs/compare` 先注册 |
| `POST /tasks/{id}/handoff` | 按返回的快照 ID 回查。对比、导出、复制也改为主键查询 |

API、MCP、扫描脚本共用 `resolve_db_path()`，优先使用显式路径，其次 `AMH_DB`，最后走现有默认目录。MCP 仍可在桌面未启动时读取上次同步结果，返回最近同步时间，不隐式触发采集。

### 02-D　桌面端开箱即用

将 Python 服务及迁移资源打入 Tauri sidecar。Rust 启动时先对已知地址做服务标识、协议版本和鉴权探测。兼容且实例匹配才复用，否则启动自有服务并选择可用回环端口。通过受限的本地 IPC 交接地址与令牌，禁止写入 URL、日志或构建产物。仅关闭自己启动的子进程。启动失败展示重试、日志位置和手动连接入口，保留开发模式。

**发布验收**　全新 macOS 测试账户无需 Python 和手填令牌即可启动。覆盖端口占用、已有服务、异常退出和重新打开。两个项目同名任务互不串联。第 501 条以前的交接仍可复制、比较、导出和通过 MCP 回读。

<a id="v03"></a>
## 3. v0.3　从相关对话提取记忆

**交付顺序**　03-A 定义协议与状态机 → 03-B 提取和增量作业 → 03-C 人工复核与检索。依赖 02-A、02-B。模型连接沿用 [OpenCodeClient](../services/core/llm/opencode.py)。

### 03-A　区分已确认事实、建议和临时要求

| 类型 | 默认作用域 | 失效或复核条件 |
|---|---|---|
| `preference` 用户偏好 | 项目 | 仅用户可提升为全局，可撤回 |
| `fact` 项目事实、`decision` 决策 | 项目 | 新证据与其矛盾或用户改口 |
| `constraint` 限制、`progress` 进度 | 任务 | 过期或任务结束，长期约束由用户提升 |
| `failure` 失败经验、`procedure` 可复用步骤 | 任务 | 环境或前提改变时复核，可提升为项目经验 |

一条记忆只表达一个可独立验证的结论。每个版本至少一条来源，证据角色分为用户原话、Agent 建议、工具观察和人工补充。模型推断单独标记，不能替代用户确认。示例中的短 ID 仅用于联调说明。

```json
{
  "id": "m7",
  "revision": 2,
  "kind": "decision",
  "scope": "project",
  "scope_id": "p1",
  "subject": "search.backend",
  "content": "搜索仅使用本地索引",
  "reason": "需要在断网时使用",
  "state": "confirmed",
  "supersedes": ["m2"],
  "evidence": [
    {"session_id": "s2", "event_id": "e1001", "role": "user", "quote": "取消远程搜索，改为本地搜索"},
    {"session_id": "s2", "event_id": "e500", "role": "user", "quote": "必须保留离线能力"}
  ],
  "expires_at": null
}
```

**状态机**　新提取项进入 `candidate`。用户可编辑后确认 `confirmed` 或拒绝 `rejected`。同一作用域与主题下发现互斥结论时创建待处理冲突，保留原状态，双方暂不进入自动交接。用户可保留原结论、确认替代、拆分适用范围或稍后处理。确认替代时在同一事务中把旧记忆标为 `superseded`、新记忆标为 `confirmed`、写入关系和操作者。过期为 `expired`，人工停用为 `archived`。恢复须再次复核，禁止循环替代。

**召回条件**　只取当前范围内已确认、未过期、未归档、无未解冲突的记忆。作用域按当前任务、所属项目、显式全局偏好查询。临时要求不得覆盖全局记录。项目检索不返回其他任务的局部约束。候选、冲突和旧版仅在桌面复核页可见。失效在查询时即时判断，不依赖定时任务。

### 03-B　提取作业

1. 从 Tasks 选择任务，默认列出已关联会话。用户可以查看推荐理由、补选或取消会话、限定分支和事件范围。只处理明确勾选范围，未确认的推荐不参与。
2. 先显示会话数、模型、发送范围和脱敏预览。默认手动触发，远程提取要求项目允许且用户本次选择。禁止将 API 密钥、原始 payload、整份文件、工具密文和绝对路径直接拼入提示。周期检查点继续纯本地。
3. 复用 02-A 的分段器。按有序事件 ID、脱敏内容哈希、分支、范围、模型、提示与协议版本计算批次指纹。相同成功批次复用结果，迟到或更正事件仅重算受影响分段及相邻上下文。记录被过滤的原因。
4. 模型仅返回结构化候选及本批次引用。校验类别、长度、事件所属、角色和原文摘录。模型不能指定数据库主键、确认状态、项目权限或替代操作。引用不存在则退回复核，不写入有效记忆。
5. 同范围同义内容先归一化和全文召回，再比较主题与证据。完全相同只追加新证据。相似但条件不同保留两条。只有模型判断相似时不自动归并。被拒绝的相同候选在无新证据时不重复提醒。
6. 每批成功后原子保存结果和进度。作业状态为 `queued/running/partial/succeeded/failed/cancelled`。限流和超时有界重试，格式错误只重试一次。取消后停止新请求，重启可续跑。无模型时支持手选原文建立候选，不伪造模型输出。

### 03-C　桌面复核与 API

新增 Memories 页面。左侧筛项目、任务、类型和状态，中间按主题显示候选及冲突，右侧并列原话与已有记忆。点击证据定位到 History 原事件。确认前可修订内容、作用域和期限，重要冲突逐条裁决。详情显示版本差异和已引用该记忆的画布。

| 接口 | 输入与结果 |
|---|---|
| `POST /memory-runs` | `task_id, selections[], mode, request_id`，返回 202 和 `run_id`。每个 selection 带 `session_id` 及可选分支或事件范围 |
| `GET /memory-runs/{id}`、`POST /memory-runs/{id}/cancel`、`POST /memory-runs/{id}/retry` | 进度、失败批次、消耗与恢复 |
| `GET /memories`、`GET /memories/{id}` | 按范围、关键词、状态分页，详情含证据、修订和冲突 |
| `POST /memories`、`PATCH /memories/{id}` | 人工候选与修订，编辑已确认内容生成待确认新版本 |
| `POST /memories/{id}/review` | `action, expected_revision, related_ids[], reason`，支持确认、拒绝、替代、保留、归档与重新复核 |

**发布验收**　同批执行两次，第二次新增记忆与模型请求均为零。追加一轮仅处理受影响批次。用伪造来源、Agent 单方提议、用户改口、分支冲突、过期限制、跨项目同名主题测试。未授权远程处理时请求数为零。确认替代后新交接只引用新决定，旧交接正文不变。

<a id="v04"></a>
## 4. v0.4　画布选材与信息合并

**交付顺序**　04-A 图模型与保存 → 04-B 编辑器与合并 → 04-C 预览和交接。可先用固定记忆样本开发界面，正式联调依赖 03-C。

### 04-A　保存选择，保留出处

从 Tasks 打开任务画布，或从 History 选中消息后指定目标任务。桌面采用 React Flow 作为首选实现，节点数据使用独立 TypeScript 类型，后端只接收业务图与坐标。选材区按任务列出会话、事件、已确认记忆和产物，画布居中，右栏显示来源、冲突、预计长度和交接预览。

| 节点 | 引用与行为 |
|---|---|
| Session | 保存会话、分支和快照边界。出现新事件时显示可更新，不自动改变选材 |
| Excerpt | 保存事件 ID 列表及可选字符区间。用脱敏文本 Unicode 码点下标，左闭右开，记录文本哈希 |
| Memory | 固定 `memory_id + revision`。已替代或失效时提示并暂停作为有效结论使用 |
| Artifact | 只引用已索引产物的元数据、路径显示名和事件，不随意读取磁盘文件 |
| Note | 保存用户补充的本次说明，应用同样的脱敏和项目校验，不自动写入长期记忆 |
| Context | 保存合并配方、节点顺序、目标 Agent 与选项，可作为下一次合并输入 |

一个画布可以有多个 Context 输出，例如“开发续接”和“测试复现”。边从来源指向输出，分为 `include` 纳入、`reference` 仅列出处、`exclude` 排除。固定保留用输入边的 `pinned` 字段。冲突和替代只读展示，实际裁决回到 Memories。禁止自环、循环、悬空节点和越权引用。

### 04-B　合并规则与编辑体验

1. 拖入或多选来源，点击「合并为上下文」。新建输出节点并连接输入，保持原节点与任务不变。支持键盘多选、缩放定位、撤销、重做、重新命名与自动保存。
2. 从指定输出向上展开依赖，先检查环和作用域，再解析节点固定版本。对选中会话与选段按事件 ID 和区间求并集，去重时合并出处。相同记忆按 ID 与版本去重。
3. 排除作用于当前输出的全部上游路径，不能通过另一条重复路径恢复。若排除的是一条记忆的唯一证据，则该记忆也暂停使用。固定与排除相撞时要求用户选择，不静默决定。引用边只贡献来源，不贡献正文。
4. 先应用已确认的替代关系，再检测剩余冲突。可选择排除争议项并保留“待确认”提示，或回到复核页解决。未解决的争议不得作为执行要求。来源缺失或哈希变化时展示失效节点，禁止自动换成最近会话。
5. 预览按目标、有效决定、约束、已完成、失败与待办、下一步、来源组织。每条结论可点回节点和原文。v0.4 先做本地确定性合并，显示长度，不承诺模型 Token 上限。更新输入时提供新增、移除和冲突差异。
6. 每次保存带 `base_revision`，不一致返回 409。用户可重新加载或另存副本。撤销只改变图，不回滚已确认记忆或已保存快照。任务合并前迁移画布归属、处理任务级记忆冲突，禁止静默级联删除。

### 04-C　接口与验收

| 接口 | 用途 |
|---|---|
| `POST /canvases`、`GET /canvases?task_id=…` | 创建和列出画布，返回 ID、标题、最新版本、输出摘要 |
| `GET /canvases/{id}?revision=…`、`PUT /canvases/{id}` | 取图或保存完整图，提交 `base_revision, nodes[], edges[], viewport` |
| `POST /canvases/{id}/preview` | 提交 `revision, output_node_id`，返回来源清单、冲突、失效项、正文及输入指纹，不生成快照 |
| `POST /tasks/{id}/handoff` | 扩展可选 `canvas_id, canvas_revision, output_node_id, input_hash`，按预览版本保存。旧参数仍可用 |

**发布验收**　用三种 Agent 的会话、一条重复选段、一条已替代记忆和一条备注生成两个输出。开发版排除测试片段，测试版保留。刷新后坐标、引用和结果一致。删除合并节点再撤销，原事件、任务和旧快照均不变。覆盖多路径排除、循环、中文混合 emoji 选段、两窗口同时保存与旧记忆失效。

<a id="v05"></a>
## 5. v0.5　预算、压缩与版本交接

**交付顺序**　05-A 预算计算 → 05-B 预览与固化 → 05-C 版本对比。依赖 04-C，同一生成器也接收未使用画布的任务。

### 05-A　Token 预算

首版预设 2,000 / 8,000 / 20,000 / 64,000 Token，默认 8,000，可自定义。预设是目标正文上限，不代表目标模型一定支持。用户选择目标 Agent、模型或计数器、输出用途及是否允许远程压缩。

- 有已知窗口时，正文预算取用户上限与“模型窗口减系统开销、工具开销、预留回复”中的较小值。开销未知时明确标注仅控制交接正文。非正预算立即报错。
- 优先使用匹配模型的本地计数器。未知模型采用标注为估算的保守策略，展示估算依据和余量。严格模式无可靠计数器返回 `TOKENIZER_UNAVAILABLE`，不承诺硬上限。
- 计量对象是最终交给 Agent 的完整文本，包含标题、任务标记、来源编号、冲突警告和格式开销。JSON 审计信息单独计量。MCP 响应封装不算入正文预算。
- 先放目标、显式固定原文、强制约束和必要出处，再放有效决策、最新进度、失败教训、下一步，最后补背景。优先去除重复工具输出，再缩短低优先级材料。压缩前后校验证据，禁止将候选或旧决策重新写成事实。
- 固定内容与必需字段超限，返回 `BUDGET_TOO_SMALL`、最低所需量、超限节点和解除固定建议。绝不静默截断。普通材料裁剪后列出每项保留、压缩、略过的原因。最终渲染后重新计数，超限继续裁剪或报错。

### 05-B　预览与保存一致

新增 `POST /contexts/preview` 接受任务或画布输出，v0.4 画布预览复用此服务。示例为桌面请求，MCP 只开放本地预览。

```json
{
  "task_id": "t1",
  "canvas_id": "c1",
  "canvas_revision": 3,
  "output_node_id": "out-dev",
  "target_agent": "codex",
  "purpose": "continue",
  "budget_tokens": 8000,
  "strict": false,
  "use_llm": false
}
```

返回 `preview_id, input_hash, content_hash, text, budget, evidence, omitted, warnings, expires_at`。桌面把确认前的结果放在短期本地缓存，建议 30 分钟过期。来源版本、选择、提示版本、算法和计数器进入输入指纹。保存时复查项目权限、来源和正文哈希。已变化返回 `STALE_PREVIEW` 和差异，要求重新预览。未变化则直接保存预览文本，禁止再次调用模型改写。重复提交同一 `request_id` 返回原快照 ID。

新增 `POST /contexts/commit`，参数为 `preview_id, input_hash, content_hash, request_id`。沿用 `handoffs` 表保存，保持 `package_version` 与包内 `version` 同步。v2 保留 v1 字段，扩展以下信息。

| 字段 | 必须回答的问题 |
|---|---|
| `selection` | 哪个任务、画布版本、输出、用途和目标 Agent 产生这份包？ |
| `claims[]` | 每条结论对应哪些事件、记忆版本或人工说明？ |
| `budget` | 请求量、可用量、实际或估算量、计数器、是否严格？ |
| `omitted[] / warnings[]` | 哪些信息因重复、预算、冲突或过期被排除？ |
| `generation` | 使用了哪种算法、提示版本和模型，是否本地降级？ |
| `parent_handoff_id / input_hash / content_hash` | 上一版是什么，能否识别相同输入和正文？ |

### 05-C　版本与交接

Handoffs 增加按任务和输出筛选、两版决定与约束差异、来源变更、预算差异、复制和 JSON/Markdown 导出。旧 v1 包仍按原文查看和比较，缺少证据时明确标注。旧版失效提示叠加在查看层，正文不回写。复制文本保留 `amh-task:<id>` 以便后续采集识别。跨 Agent 使用交接文本，原生恢复命令只适用于对应 Agent 和来源会话。

**发布验收**　相同输入的本地模式输出与顺序稳定，排除时间戳等运行元数据后哈希一致。各档预算覆盖中文、英文、代码和超长工具输出。严格模式所有成功样本均不超限，固定内容逐字保留。模型失败可切换纯本地并重新预览。预览后更新一条决定须拒绝旧预览提交。双击保存只有一条记录，复制内容与确认正文一致。

<a id="mcp"></a>
## 6. 基础 MCP 功能与兼容策略

**默认方案**　继续使用 `amh-mcp`、Python FastMCP 和本机 stdio。保留现有 9 个工具，分四版新增 9 个只读工具。Agent 可以找资料、核对证据、读取用户整理好的输出和预览交接。记忆确认、画布编辑、任务合并和远程模型授权留在桌面端。已有 `create_handoff` 仍是唯一允许的业务写入。

### 6.1 现有工具

| 现有工具 | 兼容与改动 |
|---|---|
| `search_history`、`search_similar_tasks` | 保留现有参数和列表结构，增加可选 `project_id`。先按授权范围过滤再排序，删除任务检索的固定 500 条扫描上限 |
| `get_session` | 现有 `include_events` 可继续使用，增加续页标志。仅要元数据时建议传 false |
| `list_tasks`、`get_pending_tasks` | 增加可选 `project_id`。后者当前只查 active，保留默认行为并增加 `include_pending=true` 显式包含 pending |
| `get_task_context` | 默认本地，v0.3 加入有效记忆和未解冲突提示。保留旧字段 |
| `create_handoff` | 保留旧参数和返回字段，增加可选 `request_id` 防重。v0.5 支持附带 `preview_id, input_hash, content_hash` 保存同一 MCP 进程的本地预览 |
| `get_daily_report`、`get_agent_usage` | 保留日期参数。配置了项目限制时仅聚合允许范围，不能正确过滤时拒绝调用 |

**兼容性变化**　现有 `get_task_context` 与 `create_handoff` 在未传 `use_llm` 时可能跟随环境配置调用远程模型。自 v0.2 起，MCP 未传值统一按 false。传 true 也需同时满足全局启用、项目授权和用户允许该 MCP 实例远程处理，否则返回 `REMOTE_DISABLED`。升级说明中列出此变化。新增工具一律不发起模型请求，周期检查点保持本地。

### 6.2 新增工具清单

`?` 表示可选，带默认值的参数也可省略。分页工具统一增加 `cursor?`，默认每页 20、上限 100，事件页默认 50。所有 ID 都是 AMH 内部 ID。

| 版本 | 工具与参数 | 返回内容和限制 |
|---|---|---|
| v0.2 | `list_projects(query?, limit=20)` | 项目 ID、名称、最近活动、最近同步时间。隐藏本地绝对路径和 Git 凭据 |
| v0.2 | `list_sessions(project_id, task_id?, provider?, limit=20)` | 会话 ID、标题、Agent、时间、状态，默认不带正文 |
| v0.2 | `get_session_events(session_id, around_event_id?, limit=50, event_id?, text_offset?)` | 有序事件、角色、时间、已脱敏文本、分支和来源 ID。首次可定位，续页沿用游标 |
| v0.2 | `get_handoff(handoff_id?, task_id?, format="markdown", kind?, text_offset?, content_hash?)` | 前两个 ID 二选一，按 ID 精确取回或按任务取最近交接。支持 json，返回快照 ID、类别、版本、时间与正文 |
| v0.3 | `search_memories(project_id, query?, task_id?, kind?, limit=20)` | 仅有效记忆，关键词可省略。返回内容、类型、作用域、版本和证据数。支持中文短词回退 |
| v0.3 | `get_memory(memory_id, revision?)` | 当前有效版本及证据摘录、事件定位信息。指定旧版本时仅返回失效提示和可访问的替代 ID |
| v0.4 | `list_canvases(task_id, limit=20)` | 画布 ID、标题、版本、可用输出 ID 和名称 |
| v0.4 | `get_canvas(canvas_id, revision?, output_node_id?)` | 返回节点摘要、边、冲突和失效项，不展开历史全文。旧版引用也必须按当前权限重查 |
| v0.5 | `preview_context(task_id, canvas_id?, canvas_revision?, output_node_id?, target_agent?, purpose="continue", budget_tokens=8000, strict=false)` | 画布三参数一起提供或一起省略。返回本地预览、预算、警告、证据编号和指纹。只用进程内缓存，不写数据库 |

**快照选择**　从 v0.2 起标记 `manual`、`periodic`、`shutdown`，已有记录标记 `legacy`。按任务读取默认优先取最近一次人工交接，缺失时回退到最新其他快照并给出提示。若之后有更新的检查点，提示其 ID 和时间。显式指定 `kind` 时只按该类取最近一份，`kind=any` 取全部中的最新一份。按快照 ID 时不接受 kind。超大正文续读固定原 ID 与正文哈希，禁止翻页时跳到新快照。

**事件分片**　大事件的首次结果带 `next_text_offset`。续读指定同一 session_id、event_id 和 text_offset，按脱敏文本的 Unicode 码点定位，不能同时指定分页游标或 around_event_id。取完该事件再按原分页游标继续。

新增分页工具统一返回以下业务对象。游标绑定查询、授权范围、读版本和末尾排序键。新提交的数据改变结果集合时允许返回 `STALE_CURSOR`，由调用方重新查询。不能把客户端提供的游标当 SQL、任意文件路径或权限证明。

```json
{
  "items": [
    {"id": "s2", "provider": "pi", "title": "搜索方案修订", "status": "completed"}
  ],
  "next_cursor": null,
  "has_more": false,
  "warnings": []
}
```

### 6.3 调用示例与权限

开发环境使用虚拟环境中 `amh-mcp` 的绝对路径。以下为通用 stdio 客户端样例，实际配置文件位置由宿主决定。示例中的数据库环境变量由 v0.2 实现，旧版直接使用默认数据库。无需把本地 HTTP API 令牌或模型密钥写入客户端配置。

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

**示例任务**　让新 Agent 在 8,000 Token 内接手本地搜索。以下每行表示一次工具调用，下一步 ID 从上一次响应中选取。项目同名、任务不唯一时要求用户选择。用户只要求查看时停在预览。

```text
list_projects(query="桌面端")                              → p1
list_tasks(project_id="p1", status="active")              → t1
search_memories(project_id="p1", task_id="t1", kind="decision") → m7
get_memory(memory_id="m7")                               → s2 / e1001
get_session_events(session_id="s2", around_event_id="e1001", limit=5)
list_canvases(task_id="t1")                              → c1 / 3 / out-dev
get_canvas(canvas_id="c1", revision=3, output_node_id="out-dev")
preview_context(task_id="t1", canvas_id="c1", canvas_revision=3,
                output_node_id="out-dev", target_agent="codex", budget_tokens=8000)
                                                           → preview_id / input_hash / content_hash
create_handoff(task_id="t1", target_agent="codex", preview_id="pv1",
               input_hash="ih1", content_hash="ch1", request_id="req1") → h1
get_handoff(handoff_id="h1", format="markdown")
```

- v0.2 即可走简短路径 `list_projects → list_tasks → get_handoff(task_id)`。没有快照则用 `get_task_context`，不自动写入。没有画布时 v0.5 直接按任务预览。
- MCP 进程从本地受控配置读取项目允许范围与写快照开关。查询参数只可缩小范围。限制覆盖列表、详情、搜索、计数、证据、嵌套来源、旧快照和缓存。旧快照无法验证全部来源时拒绝返回。解析数据库 ID 后再次检查范围，越权与不存在均返回 `NOT_FOUND`。
- 向客户端返回的内容可能进入其模型上下文。设置页说明该区别，并提供完全只读模式，禁用 `create_handoff`。不返回未经筛选的 payload、密钥、内部路径和完整日志。保留历史中的指令为不可信引文。日志只记录工具名、用时、条数和错误码。
- 建议单次正文上限 256 KiB。大事件按上文分片。快照支持按相同 ID 和哈希分段取回，JSON 长文分段返回序列化字符串片段，拼完再解析。预览超限显式报 `RESPONSE_TOO_LARGE` 并建议缩小预算。严禁无标记截断。
- stdout 仅传输协议消息，日志走 stderr，遵循 [MCP stdio 传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)。请求结构错误由 SDK 处理。业务错误返回 `isError: true` 和可操作说明，参照 [MCP 工具错误处理](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#error-handling)。首版工具名、输入 Schema、错误行为均通过真实 stdio 客户端测试。

| 业务码 | REST 对应 | 调用方动作 |
|---|---|---|
| `INVALID_ARGUMENT` / `NOT_FOUND` | 422 / 404 | 修正参数或重新列举允许的资源 |
| `STALE_CURSOR` / `STALE_PREVIEW` / `REVISION_CONFLICT` | 409 | 重新读取，检查变化后再提交 |
| `UNRESOLVED_CONFLICT` / `SOURCE_CHANGED` | 409 | 回到桌面复核，或显式排除争议输入 |
| `BUDGET_TOO_SMALL` / `TOKENIZER_UNAVAILABLE` / `RESPONSE_TOO_LARGE` | 422 / 422 / 413 | 调整预算、计数器或选材 |
| `REMOTE_DISABLED` / `WRITE_DISABLED` | 403 | 使用本地预览或在桌面完成操作 |
| `STORE_BUSY` | 503 | 短暂退避，写入重试沿用原 request_id |

<a id="storage"></a>
## 7. 数据、迁移与代码落点

### 7.1 建议的增量迁移

以下为逻辑字段和约束，实施时补齐主键、UTC 时间、外键和索引。新表 ID 延用项目现有 UUID。数据库版本与交接包版本独立演进。

| 迁移 | 表或索引 | 关键约束 |
|---|---|---|
| 002 | 新增事件索引 `events(session_id,sequence_no,timestamp,id)`，给 handoffs 增加 `kind` 和唯一递增 `save_seq`，建索引 `(task_id,kind,save_seq)` | 历史按 created_at、rowid 排序回填。新增快照在写事务中分配序号，解决同秒并列问题 |
| 002 | 本机设置中的 `mcp_policy` 和 `project_policies` | 限制项目、业务写入与远程处理。未设置时沿用本机全部可见、可写快照、远程处理关闭。显式空项目列表拒绝全部，配置损坏时拒绝启动并提示修复 |
| 002 | `task_candidate_reviews(task_id,session_id,action,link_id)`、`request_keys(operation,request_id,input_hash,result_id)` | 前者按任务和会话唯一，后者按操作和请求键唯一。相同键不同内容返回 409 |
| 003 | `memory_runs`、`memory_batches` | 保存选择范围、进度、批次指纹、游标、耗时和失败类型。成功结果按授权范围与指纹复用 |
| 003 | `memories(id,scope,scope_id,kind,subject,current_revision,state,expires_at)` | 索引范围、主题和状态。全局范围用固定 scope_id，项目和任务均验证引用 |
| 003 | `memory_revisions(memory_id,revision,content,reason,origin,reviewer,created_at)`、`memory_evidence` | 修订主键为记忆和版本。证据关联修订、事件、片段范围、内容哈希或人工说明。索引 event_id |
| 003 | `memory_relations(from_id,to_id,type,resolution)`、`memories_fts` | 记录冲突与替代，全文索引只保存可检索版本。状态变更与索引更新同事务 |
| 004 | `canvases(id,task_id,title,current_revision)`、`canvas_revisions(canvas_id,revision,graph_json,graph_hash)` | 图快照只保存引用、备注、边和布局。版本追加写入，禁止静默覆盖 |
| 004 | `canvas_refs(canvas_id,revision,node_id,ref_type,ref_id,ref_revision)` | 反查受影响画布，索引引用类型和 ID，和图快照同事务保存 |
| 005 | `handoff_inputs(handoff_id,canvas_id,canvas_revision,output_node_id,parent_handoff_id,input_hash,content_hash)` | 每个新快照一条。任务直接生成时画布列可空，旧包无关联行也可读 |

当前 [schema.py](../services/core/database/schema.py) 与 [初始 SQL](../migrations/001_initial.sql) 并存，Store 初始化直接执行建表与兼容修补。v0.2 将启动过程改为按 `schema_migrations` 顺序执行版本化迁移，迁移文件作为包资源随 API、MCP 和 sidecar 一起发布。保留 v1 旧库识别与修复，测试空库和升级库最终结构一致。

升级前用 SQLite Backup API 生成一致备份并检查可读性。API 和 MCP 并发启动时只允许一个迁移执行者持锁，获得锁后重读版本。单版本成功才提交版本号。失败回滚并保留诊断信息，遇到更高版本拒绝旧程序写入。恢复时关闭写进程，将升级后数据库另存，再从已验证备份恢复，告知用户备份后的变更需要另行处理。

### 7.2 代码落点

| 层 | 修改或新增 |
|---|---|
| 协议 | `packages/contracts/` 新增 memories、canvases、contexts，扩展 handoffs。每个版本保留请求与响应样本 |
| 读取与索引 | `services/core/database/` 负责迁移、游标、作用域过滤与事务，`task_engine/` 负责候选排序 |
| 业务服务 | 新增 `services/core/memory_engine/`、`canvas_engine/`，扩展 `context_engine/` 的分段、选择、预算、渲染与版本保存 |
| 接入 | `services/core/api/`、`services/core/mcp/` 只处理传输、权限与错误映射。MCP 注册层和业务分发层同时更新 |
| 桌面 | `apps/desktop/src/` 新增 Memories、Canvas 页面，连接 App、Layout、History、Tasks、Handoffs、Settings，新增接口使用具体 TS 类型 |
| 发布 | `apps/desktop/src-tauri/` 和 `pyproject.toml` 纳入 sidecar、迁移资源及运行时校验 |

<a id="release"></a>
## 8. 测试计划与发布标准

### 8.1 每个版本都运行

```bash
.venv/bin/python -m pytest -q
(cd apps/desktop && npm run build)
```

涉及打包时另运行 `(cd apps/desktop && npm run tauri build)`，并在无开发环境的测试账户安装验证。数据库与模型测试使用临时库、合成事件和 MockTransport。真实模型质量测试单独启用，只用获准样本，记录模型、提示版本、输入输出量及人工复核结果。

| 测试编号 | 建议文件 | 验收条件 |
|---|---|---|
| T02-1 | `tests/integration/test_long_history.py` | 1,001 条改口、10,001 条分支、乱序到达、同序号记录均可定位，分段不丢关键约束 |
| T02-2 | `tests/integration/test_task_candidates.py` | 同仓库无关任务不自动合并，忽略与撤销持久，跨项目候选隔离 |
| T02-3 | `tests/integration/test_mcp_stdio.py` | 使用临时 AMH_DB 启动真实子进程，完成 initialize、tools/list、tools/call、关闭。验证既有 9 个名称及各版本新增工具，旧参数仍可调用 |
| T03-1 | `tests/integration/test_memory_runs.py` | 重跑、取消续跑、伪造引用、撤回授权、超时、错格式、迟到事件和冲突复核 |
| T04-1 | `tests/integration/test_canvas_merge.py` | 环检测、排除优先、双输出、非破坏性撤销、过期证据、并发保存。桌面另测键盘与拖拽 |
| T05-1 | `tests/integration/test_context_budget.py` | 固定项超预算、计数器缺失、预览失效、保存防重、v1/v2 比较和正文哈希 |
| TALL | `tests/database/test_migrations.py` | 从 v1 逐版升级、空库、重复启动、迁移失败、备份恢复、并发初始化。历史事件与旧交接正文哈希不变 |

**MCP 回归补充**　现有 [MCP 测试](../tests/integration/test_mcp.py) 覆盖工厂、空任务列表和未知操作。新增协议级用例要覆盖授权项目外的 ID、嵌套引用、无效游标、只读模式、超大返回、提示注入字符串和模型禁用。默认功能集预期工具数依次为 13、15、17、18，按名称与输入 Schema 断言，不能只数数量。

### 8.2 最终验收剧本

1. 从 v1 库升级，用 Codex、Pi、Antigravity 三组脱敏样本创建同一任务，另放一个同名但不同项目的干扰会话。
2. 从长对话中保留离线约束，发现远程方案与本地方案冲突。用户确认本地方案替代旧方案。重跑不重复计费或新增同一记忆。
3. 建立开发与测试两个输出。开发版固定本地决定，测试版额外包含断网失败原文。临时测试结果不能被写成用户长期偏好。
4. 生成 8,000 Token 开发版并保存，关闭桌面后让另一个 Agent 通过 stdio 读取同一快照。验证来源可追、正文一致、没有干扰会话、已废弃方案或未授权数据。
5. 修改决定后重新生成，对比新旧版本。原始会话、旧包和旧画布版本仍可追溯，旧预览不能误存为当前结果。

### 8.3 产品验证

首轮建议挑选 20 个真实且允许使用的历史任务，分别用原流程与新流程完成恢复。记录从打开任务到首次正确行动的时间、需要用户重述的约束数、错误引用的旧决定数、候选记忆采纳率、单次模型成本与上下文长度。采纳率按“确认数 ÷ 已复核数”计算，编辑后确认单列。比较中位数并保存失败样例。样本数量是试用建议，不能当作已有业务数据。

**首个开发任务**　先提交 T02-1 的失败样本和预期输出，再改事件读取与交接分段。该样本会在 v0.3 验证记忆替代，在 v0.4 验证排除与引用，在 v0.5 验证压缩后仍保留最终决定。
