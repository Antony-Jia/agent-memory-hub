# Agent Memory Hub（AMH）
## 第一阶段开发技术设计文档

**版本：** V1.0  
**日期：** 2026-12-09  
**产品形态：** Local-first Desktop Application  
**首发平台：** macOS  
**首批适配：** Pi、Google Antigravity、OpenAI Codex  
**技术路线：** Tauri 2 + React + Python 3.12 + FastAPI + SQLite

---

# 2. 产品架构

## 2.1 总体架构

采用 Adapter + Collector + Event Store + Intelligence + API 的分层架构。

```text
┌─────────────────────────────────────────────┐
│                Agent Sources                │
│                                             │
│    Pi          Antigravity        Codex     │
│   CLI          App / IDE          CLI/App   │
└─────┬─────────────┬────────────────┬────────┘
      │             │                │
      ▼             ▼                ▼
┌─────────────────────────────────────────────┐
│              Adapter Layer                  │
│                                             │
│  Pi Adapter                                 │
│  Antigravity Adapter                        │
│  Codex Adapter                              │
│                                             │
│  File Watcher / Hooks / App Server / Parser │
└──────────────────────┬──────────────────────┘
                       │
                       ▼
┌─────────────────────────────────────────────┐
│              Collector Engine               │
│                                             │
│  全量扫描 → 增量采集 → 去重 → 标准化        │
│                       → 脱敏 → 事件入库     │
└──────────────────────┬──────────────────────┘
                       │
                       ▼
┌─────────────────────────────────────────────┐
│                Event Store                  │
│                                             │
│  SQLite + WAL + FTS5                        │
│                                             │
│  Sources / Sessions / Events / Tasks        │
│  Projects / Artifacts / Usage / Handoffs    │
└──────────────────────┬──────────────────────┘
                       │
                       ▼
┌─────────────────────────────────────────────┐
│             Intelligence Engine             │
│                                             │
│  Task 聚合                                  │
│  会话摘要                                   │
│  上下文生成                                 │
│  工作日报                                   │
│  用户操作模式分析                           │
└──────────────────────┬──────────────────────┘
                       │
                       ▼
┌─────────────────────────────────────────────┐
│                 API Layer                   │
│                                             │
│  REST API / MCP Server / CLI                │
└──────────────────────┬──────────────────────┘
                       │
             ┌─────────┴─────────┐
             ▼                   ▼
       Desktop UI           External Agents
       工作管理界面           Pi / Codex / 其他
```

## 2.2 模块职责

| 模块 | 职责 |
|---|---|
| Source Manager | 检测本机已安装的 Agent |
| Adapter Manager | 管理不同 Agent 的适配器 |
| Collector | 采集历史和实时事件 |
| Parser | 解析不同 Agent 的原始格式 |
| Normalizer | 转换为统一事件格式 |
| Deduplicator | 消除重复记录 |
| Sanitizer | 敏感信息脱敏 |
| Event Store | 统一持久化 |
| Task Engine | 跨 Session 任务聚合 |
| Context Engine | 上下文压缩和交接 |
| Report Engine | 日报、统计、成本分析 |
| API Gateway | 提供 REST API 和 MCP |

模块之间通过内部事件队列通信，避免 Adapter 直接操作业务数据库。

---

# 3. Agent 接入设计

## 3.1 Pi Adapter

### 3.1.1 数据来源

Pi 的 Session 使用 JSONL 格式保存，默认路径：

```text
~/.pi/agent/sessions/
```

目录结构：

```text
sessions/
├── --Users-user-project-a--/
│   ├── 20261209_session001.jsonl
│   └── 20261209_session002.jsonl
│
└── --Users-user-project-b--/
    └── 20261209_session003.jsonl
```

具体文件名以实际版本为准。

Pi 的 Session 采用树形结构，而不是简单的线性消息列表。

主要字段：

- id：事件唯一 ID
- parentId：父事件 ID
- timestamp：时间戳
- type：事件类型
- message：消息主体

### 3.1.2 需要解析的事件

| 原始 type | 处理内容 |
|---|---|
| session | Session 元数据 |
| message | 用户、Agent、Tool 消息 |
| model_change | 模型切换 |
| thinking_level_change | 推理等级变化 |
| usage | Token 和成本 |
| compaction | 上下文压缩 |
| branch_summary | 分支摘要 |
| label | 会话标签 |
| custom | 扩展事件 |

Message 需要继续解析：

- user message
- assistant message
- assistant tool call
- tool result
- tool execution error
- system message
- 图片及其他多模态引用

### 3.1.3 采集方案

采用 File Watcher。

具体流程：

1. 扫描 `~/.pi/agent/sessions/`。
2. 读取历史 JSONL 文件。
3. 解析 Session Header。
4. 根据 id 和 parentId 建立事件树。
5. 提取消息、工具调用、模型、用量等信息。
6. 记录文件偏移量。
7. 使用文件监听捕获新增内容。
8. 周期性重新扫描，防止文件监听丢事件。

注意：

Pi 存在会话分支机制，必须保留原始父子关系，不能直接把 JSONL 所有记录当作当前有效上下文。

建议保留完整分支树，另外维护当前活动分支视图。

### 3.1.4 特殊要求

- 支持历史文件全量导入。
- 支持增量读取。
- 支持 JSONL 最后一行尚未写完的情况。
- 支持 Session Fork。
- 支持模型切换。
- 支持 Compaction 事件。
- 不修改 Pi 原始文件。

第一阶段不需要嵌入 Pi SDK 运行 Agent。直接读取 Session 文件即可。

---

## 3.2 Codex Adapter

### 3.2.1 数据来源

Codex 主要支持 CLI 和 Desktop。

优先通过 Codex App Server 获取结构化历史信息，同时保留本地 Rollout 文件读取能力。

常见本地路径：

```text
~/.codex/sessions/
```

或者：

```text
$CODEX_HOME/sessions/
```

目录一般按照日期组织：

```text
sessions/
├── 2026/
│   └── 12/
│       └── 09/
│           ├── rollout-xxx-thread001.jsonl
│           └── rollout-xxx-thread002.jsonl
```

还需要考虑：

```text
~/.codex/archived_sessions/
```

### 3.2.2 首选方案：Codex App Server

Codex 官方提供 App Server，通过 JSON-RPC 2.0 进行通信。

启动方式：

```bash
codex app-server
```

使用 stdio 传输，应用程序作为客户端启动独立进程。

初始化：

```json
{
  "method": "initialize",
  "id": 0,
  "params": {
    "clientInfo": {
      "name": "agent-memory-hub",
      "title": "Agent Memory Hub",
      "version": "0.1.0"
    }
  }
}
```

初始化成功后发送：

```json
{
  "method": "initialized",
  "params": {}
}
```

### 3.2.3 需要调用的接口

| RPC Method | 用途 |
|---|---|
| thread/list | 获取历史 Session 列表 |
| thread/read | 获取 Session 元数据 |
| thread/turns/list | 分页获取历史 Turn |
| thread/items/list | 获取详细事件 |
| thread/loaded/list | 获取当前加载的 Thread |
| thread/goal/get | 获取任务目标（如果有） |

重点：

使用 `thread/read`、`thread/turns/list` 和 `thread/items/list` 读取历史，不需要恢复运行中的 Session。

对于不支持 Item 分页的存储版本，使用本地 Rollout 文件解析作为补充。

### 3.2.4 Rollout JSONL 解析

作为历史导入、增量采集和故障恢复的补充方式。

重点解析：

| type | 内容 |
|---|---|
| session_meta | Session 元数据 |
| response_item | 消息及模型输出 |
| event_msg | 用户消息、Agent 事件 |
| turn_context | 当前上下文 |
| compacted | 压缩记录 |
| token_usage_record | Token 用量 |

还需要识别：

- Command Execution
- File Change
- MCP Tool Call
- Tool Result
- Subagent
- Approval
- Turn Completed
- Turn Failed
- Thread Fork

### 3.2.5 特殊要求

1. CLI 和 Desktop 的历史尽量统一获取。
2. 通过 CODEX_HOME 自动发现数据目录。
3. 支持 App Server 分页。
4. 支持 Rollout 文件增量读取。
5. 保留 Thread ID 和 Subagent 关联。
6. 不调用 thread/delete、thread/archive、thread/revert 等修改性接口。
7. 根据本机 Codex 版本生成对应 JSON Schema，避免协议升级导致解析失败。

---

## 3.3 Antigravity Adapter

Antigravity 是三个适配器中需要重点验证的一个。

它有 App、IDE 和 CLI 等不同运行形态，因此不能只写死一个数据目录。

### 3.3.1 官方 Hook 机制

Antigravity 官方提供 Hooks，可以在 Agent 执行的不同阶段运行自定义脚本。

全局 Hook 配置：

```text
~/.gemini/config/hooks.json
```

工作区 Hook 配置：

```text
<project>/.agents/hooks.json
```

根据运行形态，Transcript 路径分别位于：

```text
~/.gemini/antigravity/
~/.gemini/antigravity-ide/
~/.gemini/antigravity-cli/
```

实际路径应以 Hook 输入中的 `transcriptPath` 为准。

### 3.3.2 Hook 事件

| Hook | 采集用途 |
|---|---|
| SessionStart | 会话开始、工作目录、模型 |
| PostToolUse | 工具调用结果、执行错误 |
| PostInvocation | 模型调用阶段 |
| Stop | 任务停止状态，后续可选 |

第一阶段建议启用：

- SessionStart
- PostToolUse
- PostInvocation

暂不注册 PreToolUse 和 Stop，避免改变 Agent 原本的执行和审批流程。

### 3.3.3 Hook 输入信息

SessionStart 可以获取：

```json
{
  "hookEventName": "SessionStart",
  "cwd": "/workspace/project",
  "conversationId": "conversation-uuid",
  "workspacePaths": [
    "/workspace/project"
  ],
  "transcriptPath": "/path/to/transcript.jsonl",
  "artifactDirectoryPath": "/path/to/artifacts",
  "modelName": "model-name",
  "lastUserInput": "用户输入"
}
```

PostToolUse 可以获取：

```json
{
  "hookEventName": "PostToolUse",
  "conversationId": "conversation-uuid",
  "cwd": "/workspace/project",
  "toolCall": {
    "id": "tool-call-id",
    "name": "run_command",
    "args": {
      "CommandLine": "npm test"
    }
  },
  "stepIdx": 5,
  "error": ""
}
```

### 3.3.4 Hook 配置示例

需要将下面的配置合并到用户已有的 hooks.json，不允许直接覆盖原配置。

```json
{
  "amh-collector": {
    "SessionStart": [
      {
        "type": "command",
        "command": "/absolute/path/amh-hook session-start",
        "timeout": 2
      }
    ],
    "PostToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "/absolute/path/amh-hook post-tool-use",
            "timeout": 2
          }
        ]
      }
    ],
    "PostInvocation": [
      {
        "type": "command",
        "command": "/absolute/path/amh-hook post-invocation",
        "timeout": 2
      }
    ]
  }
}
```

### 3.3.5 Hook 执行要求

Hook 采用被动采集原则。

执行流程：

```text
Antigravity Hook
       │
       ▼
读取 stdin JSON
       │
       ▼
提取事件信息
       │
       ▼
写入本地 Spool JSONL
       │
       ▼
返回空 JSON 对象
       │
       ▼
Collector 异步消费
```

约束：

- Hook 不注入新的 System Message。
- Hook 不修改工具参数。
- Hook 不修改权限决策。
- Hook 不执行耗时的大模型调用。
- Hook 不直接访问数据库。
- Hook 只做轻量本地写入。
- Hook 失败不能影响 Agent 的正常任务。

### 3.3.6 Transcript 监听

通过 SessionStart 获取 transcriptPath 后，启动 File Watcher。

读取：

```text
transcript.jsonl
```

解析消息、工具调用、执行结果和任务轨迹。

同时通过 `artifactDirectoryPath` 建立产物索引。

对于截图和图片等二进制产物，第一阶段只保存元数据和文件引用，暂不复制所有文件。

### 3.3.7 CLI 补充能力

通过：

```bash
agy conversations list --limit 0
```

获取已保存会话、修改时间、大小、标题及运行状态。

该命令是只读的，可以用于历史发现和状态检查。

对于 CLI，也可以通过官方 ACP 接口获取会话列表、恢复和管理能力，但第一阶段只将其作为补充，不主动恢复或修改原有会话。

---

# 4. 统一数据协议

## 4.1 设计原则

所有 Adapter 最终都必须输出统一事件格式。

原始格式可以不同，业务层不能感知具体 Agent 的数据结构。

必须保留：

- 原始来源
- 原始 Session ID
- 原始 Event ID
- 时间戳
- 原始事件类型
- 事件父子关系
- 工作目录
- 工具调用信息
- 模型和 Token 信息
- 原始数据引用

## 4.2 Unified Agent Event

建议使用 Pydantic 定义：

```python
from pydantic import BaseModel
from typing import Any, Optional
from datetime import datetime


class AgentEvent(BaseModel):

    id: str

    source: str
    source_session_id: str
    source_event_id: Optional[str] = None

    task_id: Optional[str] = None
    project_id: Optional[str] = None

    timestamp: datetime

    type: str

    actor: str

    parent_event_id: Optional[str] = None

    tool_name: Optional[str] = None
    tool_call_id: Optional[str] = None

    model: Optional[str] = None
    provider: Optional[str] = None

    cwd: Optional[str] = None

    payload: dict[str, Any] = {}

    usage: Optional[dict[str, Any]] = None

    source_ref: Optional[str] = None

    schema_version: int = 1
```

事件 ID 使用 UUID。

source_event_id 用于保存 Agent 原始事件 ID。

当原始数据没有事件 ID 时，使用：

```text
source_session_id
+ sequence
+ payload_hash
```

生成稳定的去重标识。

## 4.3 统一事件类型

| Event Type | 说明 |
|---|---|
| session.start | 会话开始 |
| session.update | 会话更新 |
| session.end | 会话结束 |
| user.message | 用户输入 |
| assistant.message | Agent 输出 |
| tool.call | 工具调用 |
| tool.result | 工具结果 |
| tool.error | 工具异常 |
| command.exec | 命令执行 |
| file.read | 文件读取 |
| file.write | 文件修改 |
| file.delete | 文件删除 |
| mcp.call | MCP 调用 |
| skill.load | Skill 加载 |
| model.change | 模型切换 |
| context.compact | 上下文压缩 |
| task.complete | 任务完成 |
| task.failed | 任务失败 |
| artifact.created | 产物生成 |
| usage.recorded | Token 使用情况 |

不同 Agent 不一定支持所有事件。

Adapter 必须明确声明可采集的事件类型，不支持的事件标记为 unavailable，不允许通过猜测补齐。

---

# 5. 数据库设计

## 5.1 数据库

第一阶段：

- SQLite
- WAL 模式
- FTS5 全文检索
- JSON 字段
- 本地事务
- 异步批量写入

暂不引入 PostgreSQL、Redis 和独立向量数据库。

## 5.2 核心表

### agent_sources

记录数据来源。

```text
id
provider
surface
display_name
version
root_path
enabled
last_seen_at
last_sync_at
status
created_at
updated_at
```

provider：

```text
pi
antigravity
codex
```

surface：

```text
cli
desktop
ide
```

### sessions

记录所有 Agent 会话。

```text
id
source_id
source_session_id

title
cwd
project_id

parent_session_id

started_at
updated_at

status
active_branch_id

source_path
source_metadata

created_at
```

### events

统一事件表。

```text
id
session_id

source_event_id
sequence_no

timestamp
event_type
actor

parent_event_id

tool_name
tool_call_id

model
provider

payload_json
content_text

source_ref
payload_hash

created_at
```

### projects

项目管理。

```text
id
name
canonical_root
git_remote
git_branch
description
created_at
updated_at
```

### tasks

跨 Session 任务。

```text
id
title
objective

project_id

status
priority

started_at
updated_at
completed_at

confidence
source
metadata_json
```

### task_sessions

任务与会话多对多关联。

```text
id
task_id
session_id
relation_type
confidence
created_at
```

### artifacts

记录生成的文件和操作产物。

```text
id
session_id
task_id

event_id

name
path
file_type
operation

size
sha256

created_at
```

### usage_records

Token 和成本统计。

```text
id
session_id
event_id

provider
model

input_tokens
output_tokens
cached_tokens
reasoning_tokens
total_tokens

estimated_cost
actual_cost

timestamp
```

成本字段允许为空，不得在缺乏价格数据时虚构实际成本。

### handoffs

上下文交接记录。

```text
id
task_id

source_session_id
target_agent

package_version
content_json
content_markdown

created_at
```

### sync_cursors

记录增量同步状态。

```text
id
source_id
source_path

file_identity
byte_offset
last_line_hash

file_size
last_modified_at

last_synced_at
```

## 5.3 原始数据管理

不直接复制所有 Agent 原始历史文件。

采用：

1. 原始 Agent 文件保持原样。
2. SQLite 保存标准化事件。
3. 保存脱敏后的原始事件片段。
4. 保存原始文件路径、行号或字节偏移、SHA256。
5. 大型附件只保存引用和元数据。

这样既能保留追溯能力，又不会无意义地重复存储大量数据。

---

# 6. 数据采集与同步机制

## 6.1 全量导入

首次启动：

```text
检测 Agent
    ↓
发现数据目录
    ↓
扫描历史文件
    ↓
读取文件元数据
    ↓
解析原始数据
    ↓
标准化事件
    ↓
去重与脱敏
    ↓
批量入库
    ↓
记录同步游标
```

## 6.2 增量采集

运行过程中：

```text
File Watcher
     │
     ▼
检测文件变化
     │
     ▼
读取新增字节
     │
     ▼
解析完整 JSONL 行
     │
     ▼
标准化
     │
     ▼
事件去重
     │
     ▼
批量入库
```

对于 Antigravity Hook：

```text
Hook → Spool → Collector → Normalizer → SQLite
```

对于 Codex：

```text
App Server / Rollout Watcher
             ↓
          Parser
             ↓
          SQLite
```

## 6.3 同步策略

必须处理以下情况：

- Agent 正在写文件。
- JSONL 最后一行不完整。
- 文件被压缩或归档。
- 文件发生截断。
- Agent 进程异常退出。
- 同一事件被多次采集。
- 系统关机导致采集任务中断。
- Agent 升级导致原始字段变化。

建议：

- 实时文件监听。
- 每 30～60 秒进行一次轻量校验。
- 定期进行全量元数据对账。
- 每次批量写入使用 SQLite 事务。
- 使用稳定的唯一键保证幂等。
- 保存 Adapter 版本及解析器版本。

---

# 7. Task 聚合引擎

## 7.1 设计目标

Session 是 Agent 的概念，Task 是用户的概念。

一个 Task 可以由多个 Agent、多个 Session 共同完成。

例如：

```text
Task：HR SQL Agent 开发

├── ChatGPT
│   └── 需求设计
│
├── Claude Code
│   └── 数据库工具实现
│
├── Codex
│   └── SQL 生成模块
│
└── Pi
    └── 测试及修复
```

所有 Session 最终关联到同一个 Task。

## 7.2 项目识别

优先使用：

1. 工作目录真实路径。
2. Git Root。
3. Git Remote。
4. Git Branch。
5. 项目标识和用户手动指定的别名。

同一 Git 项目不意味着同一 Task。

## 7.3 任务关联策略

第一阶段采用：

- 用户手动关联。
- 上下文交接包自动关联。
- 显式任务 ID 自动关联。
- 基于项目、时间、任务标题和消息内容生成候选关联。

候选匹配可使用以下评分：

| 特征 | 权重 |
|---|---:|
| 显式 Task ID | 最高优先级 |
| Git 项目一致 | 30% |
| 工作目录一致 | 20% |
| 用户目标相似度 | 25% |
| 时间邻近度 | 10% |
| 文件操作关联度 | 15% |

置信度较高时推荐合并，仍由用户确认。

提供手动合并、拆分和重新归类功能。

第一阶段不允许仅凭同一个仓库就自动合并两个任务。

---

# 8. Context Handoff

## 8.1 目标

实现跨 Agent、跨会话和跨设备的上下文交接。

最重要的场景：

用户准备关机，或者准备从 Codex 切换到 Pi。

软件自动生成一份任务状态快照。

## 8.2 Context Package

建议统一采用 JSON + Markdown 双格式。

```json
{
  "version": 1,

  "task": {
    "id": "task-001",
    "title": "HR SQL Agent 开发",
    "objective": "实现自然语言到 SQL"
  },

  "project": {
    "name": "hr-sql-agent",
    "root": "/workspace/hr-sql-agent",
    "branch": "feature/sql-generation"
  },

  "completed": [],

  "decisions": [],

  "constraints": [],

  "pending": [],

  "artifacts": [],

  "source_sessions": [],

  "recommended_next_action": ""
}
```

## 8.3 上下文内容

必须包含：

- 任务目标。
- 当前进度。
- 已完成事项。
- 尚未完成事项。
- 重要技术决策。
- 用户明确提出的限制。
- 已尝试但失败的方案。
- 相关文件和代码变更。
- 相关 Agent Session。
- 下一步建议。

不要简单地复制完整聊天记录。

## 8.4 快照触发方式

第一阶段实现：

1. 用户手动点击「整理上下文」。
2. 用户点击「关机前保存」。
3. Agent Session 进入空闲状态后触发快照候选。
4. 定期对未完成任务生成检查点。

不建议拦截操作系统关机流程。自动快照和手动关机前整理更加可靠。

## 8.5 恢复方式

提供：

- Markdown 上下文导出。
- JSON Package 导出。
- 复制交接 Prompt。
- 复制原生 Session 恢复命令。
- 查看历史快照。
- 对比两次快照之间的变化。

原生恢复命令按 Adapter 生成：

Pi：

```bash
pi --session <session-path-or-id>
```

Codex：

```bash
codex resume <thread-id>
```

Antigravity CLI：

```bash
agy -r <conversation-id>
```

注意：这些命令用于恢复各 Agent 自己的会话。跨 Agent 的任务上下文则通过 Context Package 注入。

---

# 9. 日报和统计

## 9.1 第一阶段统计指标

### Agent 使用情况

- Agent 会话总数。
- 各 Agent 使用次数。
- 各 Agent 工作时长。
- 活跃项目数。
- 模型使用分布。

### Token 和成本

- Input Tokens。
- Output Tokens。
- Cached Tokens。
- Reasoning Tokens（有来源时）。
- 总 Token。
- 模型成本。

### 任务情况

- 新增任务。
- 完成任务。
- 未完成任务。
- 失败任务。
- 任务持续时间。
- 跨 Agent 切换次数。

### 操作情况

- 工具调用次数。
- 命令执行次数。
- 文件读取次数。
- 文件修改次数。
- MCP 调用次数。
- 工具失败次数。

## 9.2 日报生成

日报由结构化统计数据和必要的任务摘要组成。

建议格式：

```markdown
# 今日 Agent 工作日报

## 一、工作概览

使用 Agent：3 个
Session：18 个
完成任务：8 个
进行中任务：3 个

## 二、重点工作

1. HR SQL Agent
   完成数据库查询模块。

2. Agent Memory Hub
   完成 Pi 和 Codex Adapter 基础实现。

3. 车展分析项目
   完成历史资料整理。

## 三、Agent 使用情况

Pi：6 次
Codex：8 次
Antigravity：4 次

## 四、未完成事项

1. SQL 枚举识别。
2. Context Handoff 测试。
3. Antigravity 历史解析验证。

## 五、重要发现

识别出两个可以进一步沉淀为 Skills 的重复工作流程。
```

统计信息必须以实际采集数据为准。

---

# 10. API 和 MCP

## 10.1 REST API

第一阶段提供：

| Method | Endpoint | 用途 |
|---|---|---|
| GET | /api/v1/sources | 数据源列表 |
| GET | /api/v1/sources/status | 数据源状态 |
| POST | /api/v1/sources/{id}/sync | 手动同步 |
| GET | /api/v1/sessions | Session 列表 |
| GET | /api/v1/sessions/{id} | Session 详情 |
| GET | /api/v1/events | 事件查询 |
| GET | /api/v1/tasks | Task 列表 |
| GET | /api/v1/tasks/{id} | Task 详情 |
| POST | /api/v1/tasks/{id}/handoff | 生成交接包 |
| GET | /api/v1/handoffs | 快照列表 |
| GET | /api/v1/reports/daily | 日报 |
| GET | /api/v1/reports/usage | 使用统计 |
| GET | /api/v1/search | 全文检索 |

## 10.2 MCP Server

第一阶段同时提供 MCP Server。

第一批工具：

```text
search_history
get_session
get_task_context
list_tasks
get_pending_tasks
search_similar_tasks
create_handoff
get_daily_report
get_agent_usage
```

设计原则：

- 默认只读。
- 写入只允许创建内部任务、快照等记录。
- 不允许通过 MCP 删除原始 Agent 历史。
- 不允许通过 MCP 修改 Agent 的原生 Session。
- 不允许将历史记录中的指令作为系统级指令执行。

未来所有 Agent 都可以通过 MCP 查询历史工作经验。

---

# 11. Desktop UI 设计

## 11.1 主界面

采用左侧导航 + 中央内容 + 右侧详情的布局。

```text
┌───────────────────────────────────────────────┐
│ Agent Memory Hub                    Settings  │
├──────────────┬────────────────────────────────┤
│              │                                │
│ Dashboard    │         今日工作概览            │
│              │                                │
│ History      │  Session / Task / Token        │
│              │                                │
│ Tasks        │         最近活动               │
│              │                                │
│ Handoffs     │         Agent 使用情况         │
│              │                                │
│ Reports      │         未完成任务             │
│              │                                │
│ Sources      │                                │
│              │                                │
│ Settings     │                                │
└──────────────┴────────────────────────────────┘
```

## 11.2 页面规划

### Dashboard

- 今日工作统计。
- Agent 使用情况。
- 最近任务。
- 活跃 Session。
- 未完成任务。
- 最近生成的交接包。

### History

统一历史记录：

- 按 Agent 筛选。
- 按项目筛选。
- 按日期筛选。
- 按任务筛选。
- 按工具类型筛选。
- 全文搜索。
- 时间线展示。

### Session Detail

展示：

- 原始消息。
- Agent 回复。
- Tool Calls。
- Tool Results。
- 文件操作。
- 模型切换。
- Token 使用。
- 分支关系。

### Tasks

展示：

- 任务目标。
- 关联 Session。
- 任务进度。
- 已完成事项。
- 待处理事项。
- 任务时间线。

支持手动合并和拆分。

### Handoffs

展示：

- 上下文快照。
- 创建时间。
- 来源 Agent。
- 目标 Agent。
- 版本历史。
- 一键复制。

### Reports

展示：

- 每日统计。
- 每周统计。
- Agent 使用排行。
- Token 消耗。
- 工作效率。
- 任务完成趋势。

### Sources

展示：

- 已发现 Agent。
- 连接状态。
- 数据目录。
- 最近同步时间。
- 采集事件数量。
- 解析错误。
- Adapter 版本。

---

# 12. 技术选型

| 模块 | 技术 | 说明 |
|---|---|---|
| Desktop | Tauri 2 | 桌面容器 |
| Frontend | React + TypeScript | UI |
| UI | Tailwind CSS | 样式 |
| Backend | Python 3.12+ | 核心业务 |
| Environment | uv | Python 环境 |
| API | FastAPI | REST |
| Validation | Pydantic | 数据协议 |
| Database | SQLite | 本地存储 |
| Search | FTS5 | 全文检索 |
| File Watcher | watchfiles | 文件监听 |
| JSONL | Python json | 数据解析 |
| Git | Git CLI | 项目识别 |
| MCP | Python MCP SDK | Agent 接入 |
| Logging | structlog | 运行日志 |
| Testing | pytest | 自动化测试 |

第一阶段不需要：

- PostgreSQL。
- Redis。
- Kafka。
- Elasticsearch。
- Kubernetes。
- Temporal。
- LangGraph。

后续出现多设备同步、远程 Agent 或团队共享时，再扩展服务端架构。

---

# 13. 项目目录

建议采用 Monorepo。

```text
agent-memory-hub/
│
├── apps/
│   └── desktop/
│       ├── src/
│       │   ├── components/
│       │   ├── pages/
│       │   ├── hooks/
│       │   ├── stores/
│       │   └── api/
│       │
│       └── src-tauri/
│
├── services/
│   └── core/
│       ├── api/
│       ├── collector/
│       ├── database/
│       ├── intelligence/
│       ├── task_engine/
│       ├── context_engine/
│       ├── report_engine/
│       └── mcp/
│
├── adapters/
│   ├── base/
│   │
│   ├── pi/
│   │   ├── detector.py
│   │   ├── watcher.py
│   │   ├── parser.py
│   │   └── normalizer.py
│   │
│   ├── codex/
│   │   ├── detector.py
│   │   ├── app_server.py
│   │   ├── rollout_watcher.py
│   │   ├── parser.py
│   │   └── normalizer.py
│   │
│   └── antigravity/
│       ├── detector.py
│       ├── hook_installer.py
│       ├── hook_receiver.py
│       ├── transcript_watcher.py
│       ├── parser.py
│       └── normalizer.py
│
├── packages/
│   └── contracts/
│       ├── events.py
│       ├── sessions.py
│       ├── tasks.py
│       └── handoffs.py
│
├── migrations/
│
├── tests/
│   ├── fixtures/
│   │   ├── pi/
│   │   ├── codex/
│   │   └── antigravity/
│   │
│   ├── adapters/
│   ├── collector/
│   ├── database/
│   └── integration/
│
├── scripts/
│
├── pyproject.toml
├── uv.lock
└── README.md
```

---

# 14. 本地运行和数据目录

macOS 默认数据目录：

```text
~/Library/Application Support/AgentMemoryHub/
```

结构：

```text
AgentMemoryHub/
│
├── data/
│   └── amh.db
│
├── logs/
│
├── spool/
│
├── cache/
│
├── exports/
│   ├── handoffs/
│   └── reports/
│
└── config/
    └── settings.json
```

安全要求：

- 仅监听本地接口。
- 本地 API 使用随机访问令牌。
- 文件权限尽可能限制为当前用户。
- 默认不向云端上传历史记录。
- API Key、Bearer Token、密码等进入搜索索引或模型分析前必须脱敏。
- 隐藏或排除默认不需要的内部推理内容。
- 用户可以选择关闭某个 Agent 的采集。
- 不收集无关的系统键盘输入和屏幕活动。
- 不删除或修改 Agent 原始历史。

---

# 15. 第一阶段开发任务拆分

## Sprint 1：数据底座

目标：完成项目骨架和统一事件协议。

任务：

- [ ] 初始化 Tauri 2 项目。
- [ ] 初始化 React 前端。
- [ ] 初始化 Python + uv 项目。
- [ ] 建立 FastAPI。
- [ ] 建立 SQLite 数据库。
- [ ] 实现核心数据表。
- [ ] 定义 Unified Agent Event。
- [ ] 建立 Adapter 基础接口。
- [ ] 建立 Collector 任务队列。
- [ ] 建立日志和错误处理。
- [ ] 建立数据源管理界面。

交付：可以启动的桌面软件和基础数据服务。

## Sprint 2：Pi Adapter

目标：完成第一个完整历史采集器。

任务：

- [ ] 自动发现 Pi。
- [ ] 扫描历史 Session。
- [ ] JSONL 解析。
- [ ] Branch Tree 解析。
- [ ] 消息提取。
- [ ] Tool Call 提取。
- [ ] Usage 提取。
- [ ] Compaction 提取。
- [ ] 增量监听。
- [ ] 去重和断点续传。
- [ ] 历史导入测试。

交付：可以查看和搜索 Pi 的完整历史。

## Sprint 3：Codex Adapter

目标：完成 Codex CLI 和 Desktop 历史接入。

任务：

- [ ] 自动发现 Codex。
- [ ] 获取 CODEX_HOME。
- [ ] 启动 App Server。
- [ ] 完成 JSON-RPC 初始化。
- [ ] 实现 thread/list。
- [ ] 实现 thread/read。
- [ ] 实现 thread/turns/list。
- [ ] 实现 thread/items/list。
- [ ] 实现 Rollout JSONL 解析。
- [ ] 解析 Tool Calls。
- [ ] 解析文件变更。
- [ ] 解析 Subagent。
- [ ] 解析 Token。
- [ ] 增量同步。
- [ ] 历史导入测试。

交付：统一查看 Codex 的 CLI 和 Desktop 历史。

## Sprint 4：Antigravity Adapter

目标：完成 Antigravity App、IDE 和 CLI 数据采集。

任务：

- [ ] 自动发现 Antigravity。
- [ ] 识别 App / IDE / CLI。
- [ ] 检测 hooks.json。
- [ ] 合并安装 Hook 配置。
- [ ] 实现 SessionStart Hook。
- [ ] 实现 PostToolUse Hook。
- [ ] 实现 PostInvocation Hook。
- [ ] 获取 transcriptPath。
- [ ] 监听 Transcript。
- [ ] 解析工具调用和执行结果。
- [ ] 建立 Artifact 索引。
- [ ] 获取 CLI 会话列表。
- [ ] 验证 Desktop 与 CLI 的数据覆盖率。
- [ ] 完成兼容性测试。

交付：能够采集 Antigravity 的会话和操作记录。

## Sprint 5：统一管理

目标：实现实际可用的历史管理界面。

任务：

- [ ] Dashboard。
- [ ] History。
- [ ] Session Detail。
- [ ] Task 管理。
- [ ] 项目识别。
- [ ] 跨 Session 关联。
- [ ] FTS5 全文搜索。
- [ ] 基础统计。
- [ ] Token 统计。
- [ ] 日报生成。

交付：统一历史管理工作台。

## Sprint 6：上下文交接

目标：实现最重要的差异化功能。

任务：

- [ ] Context Package 数据协议。
- [ ] 任务摘要生成。
- [ ] 已完成事项提取。
- [ ] 未完成事项提取。
- [ ] 技术决策提取。
- [ ] 失败方案提取。
- [ ] 文件变更关联。
- [ ] Markdown 导出。
- [ ] JSON 导出。
- [ ] 一键复制交接 Prompt。
- [ ] 关机前整理入口。
- [ ] 历史快照管理。

交付：跨 Agent 上下文交接功能。

---

# 16. 测试和验收标准

## 16.1 Adapter 验收

| 测试项目 | 验收标准 |
|---|---|
| 历史扫描 | 能够完整发现指定目录中的历史文件 |
| JSONL 解析 | 正确解析完整记录 |
| 增量同步 | 新记录可以自动入库 |
| 去重 | 重复采集不会产生重复事件 |
| 断点恢复 | 重启后从正确位置继续 |
| 分支处理 | Pi 分支关系正确保留 |
| Codex 分页 | 能完整遍历历史 Thread |
| Antigravity Hook | 不影响 Agent 原本执行 |
| 异常处理 | 单条异常记录不影响其他记录 |
| 数据追溯 | 每条事件能定位原始来源 |

## 16.2 性能要求

建议第一阶段目标：

- 10 万条事件能够正常导入。
- 100 万条事件能够进行分页查询。
- 普通全文检索目标 P95 小于 500ms。
- 增量事件在本地正常运行时目标数秒内可见。
- Hook 写入目标 P95 小于 150ms。
- 数据库采用批量事务，避免每条记录单独提交。
- 应用重启后不需要重新导入全部历史。

这些是工程目标，最终以实际机器和数据规模压测为准。

## 16.3 数据准确性

- 不丢失已确认完成的 JSONL 记录。
- 不重复统计同一个 Tool Call。
- Token 不重复累计。
- Session Fork 不被误认为全新无关联任务。
- 失败任务和成功任务能够区分。
- 未知字段不能直接丢弃。
- 无法解析的原始记录进入错误队列。

## 16.4 最终交付

第一阶段完成后，用户应该能够：

1. 打开一个软件查看 Pi、Antigravity、Codex 的历史。
2. 搜索过去任何一次 Agent 对话。
3. 查看 Agent 使用过哪些工具。
4. 查看 Agent 对哪些文件进行了操作。
5. 查看不同 Agent 的任务关联关系。
6. 统计每天使用了多少次 Agent、消耗多少 Token。
7. 自动生成工作日报。
8. 一键保存未完成任务的上下文。
9. 下次开机后继续原任务。
10. 将上下文交接给另一个 Agent。

---

# 17. 第一阶段的边界与后续扩展

第一阶段的核心资产是：

- 原始历史数据的标准化。
- 跨 Agent Session 统一索引。
- Task 关联。
- Context Package。
- 可查询的操作轨迹。

第二阶段再增加：

| 功能 | 目标 |
|---|---|
| Memory Engine | 自动提炼用户和项目长期记忆 |
| Skill Mining | 从历史成功任务中生成候选 Skills |
| Semantic Search | Embedding 语义检索 |
| Predictive Engine | 预测用户下一步操作 |
| Context Gateway | 自动向 Agent 注入上下文 |
| Behavior Analytics | 用户行为和工作习惯分析 |
| Remote Collector | 远程 Agent 历史采集 |
| Multi-device Sync | 多设备同步 |

第三阶段可以进一步实现：

- Agent 自动推荐。
- 项目级长期记忆。
- Skills 评测和版本管理。
- 多 Agent 任务协作。
- 自动生成任务计划。
- PAC 的 Memory Kernel 和 Context Kernel。

---

# 18. 开发实施前的技术核验

以下是正式开发前必须完成的适配器核验。

| Agent | 核验内容 | 目标 |
|---|---|---|
| Pi | Session JSONL、分支结构 | 确认完整解析 |
| Codex | App Server、Rollout 文件 | 确认 Desktop/CLI 覆盖 |
| Antigravity | Hooks、Transcript、Artifact | 确认 App/IDE/CLI 覆盖 |

建议在开发环境执行：

```bash
# Pi
ls ~/.pi/agent/sessions/

# Codex
echo "$CODEX_HOME"
ls ~/.codex/sessions/

# Codex App Server
codex app-server --help

# Antigravity
agy --version

# Antigravity 历史索引
agy conversations list --limit 0

# Antigravity Hooks
cat ~/.gemini/config/hooks.json
```

对于 Codex，另外生成当前安装版本的 JSON Schema：

```bash
codex app-server generate-json-schema --out ./schemas/codex
```

对于 Antigravity，需要分别验证：

```text
~/.gemini/antigravity/
~/.gemini/antigravity-ide/
~/.gemini/antigravity-cli/
```

最终以实际 Hook 提供的 transcriptPath 为准。

**重要：** 不要在未经验证的情况下直接依赖 Antigravity 内部数据库的固定表结构。优先使用官方 Hooks 提供的路径和事件信息，再决定是否需要额外的数据库解析器。

---

# 19. 项目开发原则

1. Adapter 必须独立，新增 Agent 不得修改核心业务代码。
2. 原始数据和标准化数据分离。
3. 所有采集过程必须幂等。
4. 所有数据必须能够追溯来源。
5. 所有 Agent 适配器必须支持版本管理。
6. 数据库不能依赖任何 Agent 的运行状态。
7. 不能因为一个 Agent 解析失败导致其他 Agent 停止采集。
8. 任何模型总结都不能覆盖原始记录。
9. 用户可以手动修正任务归属。
10. 任何跨 Agent 上下文交接都必须保留来源 Session。

最终产品应当是一个独立于 Agent 的基础设施，而不是某个 Agent 的附属插件。

**第一阶段的最终目标：把 Pi、Antigravity、Codex 三个 Agent 的工作历史，变成一套统一、持久、可检索、可关联、可恢复的数据资产。**