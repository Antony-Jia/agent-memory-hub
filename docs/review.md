我重新 Review 了当前工作区的代码，并对照之前的 [v0.5.1～v0.5.3 技术改进计划](/Users/jiafan/Documents/jf/ContextManger/docs/improvement-v0.5.1-v0.5.3.md) 做了复查。

**这次改进很明显，尤其是远程授权、记忆提取范围、MCP 权限、画布交互和自动化测试。** 不过，我仍然发现了几个现有测试没有覆盖的问题，其中三个建议在正式发布前优先解决。

# 一、当前整体评估

本轮代码相对于初始提交，已有 26 个跟踪文件发生变化，新增约 2,972 行代码，另外还有尚未纳入 Git 的新文件。

| 模块 | 上次评估 | 本次评估 |
|---|---:|---:|
| 数据可靠性 | 85% | 90% |
| Memory Engine | 75% | 85% |
| Context Canvas | 60% | 78% |
| Context Generation | 70% | 83% |
| MCP | 80% | 90% |
| 数据库与迁移 | 85% | 90% |
| 产品交互 | 55% | 75% |
| **综合完成度** | **约 72%** | **约 84%** |

以上为基于代码实现和验收要求的工程估算，产品交互部分尚未经过完整的桌面实操验证。

### 实际测试结果

| 检查项目 | 结果 |
|---|---|
| Python 自动化测试 | ✅ 102 项全部通过 |
| 上一轮测试数量 | 73 项 |
| 新增测试 | 29 项 |
| TypeScript 类型检查 | ✅ 通过 |
| Vite 生产构建 | ✅ 通过 |
| 画布跨节点排除模拟测试 | ❌ 未通过 |
| 交接快照故障恢复模拟测试 | ❌ 未通过 |
| 不同 Token 预算指纹测试 | ❌ 未通过 |

---

# 二、上次 Review 的问题修复情况

| 上次发现的问题 | 当前状态 | 评价 |
|---|---|---|
| 未授权项目调用远程模型 | ✅ 已修复主要路径 | 默认本地处理，增加统一授权策略 |
| 跨项目记忆搜索 | ✅ 已修复主要路径 | 增加项目与任务一致性校验 |
| 无效事件范围扩大提取范围 | ✅ 已修复 | 增加固定的来源清单 |
| 未确认记忆被 MCP 读取 | ✅ 已修复主要路径 | 增加有效状态判断 |
| 上下文证据全部指向同一事件 | ✅ 已修复原复现用例 | 已有独立证据绑定 |
| 空预览恢复被裁剪内容 | ✅ 已修复 | 当前选择拒绝空内容提交 |
| MCP 分页限制 | 🟡 大部分修复 | 增加分页及权限范围绑定 |
| 画布多路径排除 | ❌ 仍未完整修复 | 本轮再次复现 |
| 快照重复提交 | 🟡 部分修复 | 正常重试有效，故障恢复仍有问题 |

这次值得肯定的是，已经新增了不少针对性回归测试，尤其是记忆提取撤权、来源变化、迁移中断恢复等场景。

---

# 三、本轮发现的核心问题

## 🔴 P0-1：画布排除仍然存在逻辑错误

代码位置：[canvas_engine/engine.py:315](/Users/jiafan/Documents/jf/ContextManger/services/core/canvas_engine/engine.py#L315)

这是上次提出过的问题，本轮仍然存在。

我重新构造了一个画布。

```text
Session A ───────── Include ───┐
                               ├── Context
Session A 中的消息 1 ─ Exclude ─┘
```

其中消息 1 的内容是：

> 必须保留离线能力

实际执行结果如下。

```text
excluded present = True

omitted = [
  {
    "node_id": "ex",
    "type": "excerpt",
    "reason": "excluded for this output"
  }
]
```

也就是说，系统已经告诉用户这条消息被排除了，但最终上下文仍然包含它。

### 为什么现有测试通过了？

现有测试主要验证同一个节点通过不同连接路径进行 Include 和 Exclude。

我的测试验证的是两个不同节点引用了同一份底层信息。

这两种情况需要分别处理。

### 建议修复

建立统一的事件区间解析机制。

```text
解析全部上游节点
        ↓
展开为 Event ID + 文本区间
        ↓
计算 Include 并集
        ↓
计算 Exclude 并集
        ↓
检查 Pin 与 Exclude 冲突
        ↓
执行区间差集
        ↓
生成正文与证据
```

同时要确保排除的信息不会通过引用、记忆证据或者远程模型输入重新出现。

**这个问题直接影响画布的信息控制能力，仍然属于发布阻断项。**

---

## 🔴 P0-2：交接包保存失败后，会产生重复快照

代码位置：

- [preview.py:576](/Users/jiafan/Documents/jf/ContextManger/services/core/context_engine/preview.py#L576)
- [main.py:856](/Users/jiafan/Documents/jf/ContextManger/services/core/api/main.py#L856)

目前已经增加了 `request_id` 防重机制，这是正确的方向。

但创建快照、保存快照来源关联、写入请求防重记录，仍然分别执行。

我进行了故障注入测试，在快照创建成功后，模拟来源关联写入失败。

| 操作 | API 返回 | 数据库快照数量 |
|---|---|---:|
| 初始状态 | — | 0 |
| 第一次保存，中途发生异常 | 500 | 1 |
| 使用相同 request_id 重试 | 201 | 2 |

这意味着用户看到保存失败时，数据库实际上已经写入了一份不完整的快照。

### 建议修复

将以下操作放在同一个 SQLite 写事务内：

```text
BEGIN IMMEDIATE

1. 检查请求防重键
2. 校验来源版本
3. 创建 Handoff
4. 写入 Handoff Inputs
5. 保存 Request Key

COMMIT
```

任意一个步骤失败都需要整体回滚。

还应增加两个测试：

- 写入 Handoff 后异常退出。
- 写入 Handoff Inputs 后异常退出。

只有这两个测试都通过，才能证明故障恢复场景下的防重机制有效。

---

## 🔴 P0-3：用户预览的记忆范围和实际提交范围可能不同

代码位置：

- [Memories.tsx:165](/Users/jiafan/Documents/jf/ContextManger/apps/desktop/src/pages/Memories.tsx#L165)
- [MemoryEngine:891](/Users/jiafan/Documents/jf/ContextManger/services/core/memory_engine/engine.py#L891)
- [MemoryEngine:903](/Users/jiafan/Documents/jf/ContextManger/services/core/memory_engine/engine.py#L903)

现在已经可以在记忆提取前预览事件数量、内容样本和预计 Token 消耗。

但是预览和正式提取会分别解析一次会话范围。

我进行了如下模拟：

```text
用户预览 Session A
        ↓
预览显示 4 条事件
        ↓
Agent 又产生了 1 条新消息
        ↓
用户点击正式提取
        ↓
实际解析出 5 条事件
```

实际结果：

```text
estimate events = 4
actual manifest = 5
```

这意味着在持续运行的 Agent 会话中，用户预览之后新增的消息可能进入远程提取范围。

本次只验证了来源范围差异，没有发送真实远程请求。

### 建议修复

预览接口返回一个固定的选择清单。

```json
{
  "selection_id": "selection_001",
  "selection_hash": "sha256...",
  "event_count": 4,
  "estimated_tokens": 3200,
  "expires_in": 1800
}
```

正式提交时引用已经确认的清单。

如果来源发生变化，提供两个明确选项：

- 按原来确认的范围继续。
- 重新预览最新内容。

特别是远程模型提取，建议把这项作为必经步骤。

---

## 🟠 P1-1：不同的 Token 预算产生了相同的输入指纹

位置：[preview.py:84](/Users/jiafan/Documents/jf/ContextManger/services/core/context_engine/preview.py#L84)

我对同一个任务使用不同预算进行了测试。

| 参数 | 第一次 | 第二次 |
|---|---:|---:|
| Token 预算 | 150 | 8,000 |
| 输出文本长度 | 253 字符 | 439 字符 |
| Input Hash | `97f218e0...` | `97f218e0...` |

生成结果不同，但输入指纹完全一致。

目前还有独立的 `content_hash` 和 `preview_id`，因此不能直接判定发生了错误保存。不过未来在做缓存复用、版本对比、快照重建时，这个设计容易产生歧义。

建议将以下字段加入生成指纹：

- `budget_tokens`
- `model`
- `strict`
- `use_llm`
- `tokenizer_version`
- `compression_algorithm`
- `prompt_version`

我更推荐将指纹拆成三类：

| 指纹 | 作用 |
|---|---|
| `source_hash` | 判断原始信息有没有变化 |
| `generation_hash` | 判断生成配置有没有变化 |
| `content_hash` | 判断最终结果有没有变化 |

这样未来做增量生成和版本比较会方便很多。

---

## 🟠 P1-2：压缩后的 JSON 仍然保存被裁剪的原文

位置：[preview.py:355](/Users/jiafan/Documents/jf/ContextManger/services/core/context_engine/preview.py#L355)

目前 `omitted` 字段会记录原始文本。

```python
omitted.append({
    "item": item.get("text"),
    "kind": item.get("kind"),
    "reason": "compressed for budget"
})
```

同时，返回结果中的 `evidence` 仍然使用完整来源集合。

我通过 150 Token 的模拟样本确认，保存后的 JSON 中仍然保留了被压缩条目的 240 个字符原文。

这会带来两个问题：

1. Agent 如果获取完整 JSON，实际消耗可能明显超过正文预算。
2. 用户看到的交接正文和机器能够读取的信息范围存在差异。

建议把交接数据分成两个独立部分。

| 数据 | 使用范围 |
|---|---|
| Context Package | 交给 Agent 的有效上下文 |
| Audit Manifest | AMH 本地保存的生成依据及审计记录 |

Agent 默认获取第一部分，需要原文时再通过受权限控制的工具读取。

---

## 🟠 P1-3：预览缓存没有主动回收机制

位置：[preview.py:443](/Users/jiafan/Documents/jf/ContextManger/services/core/context_engine/preview.py#L443)

目前的实现已经设置了 30 分钟过期时间，但过期检查主要发生在读取缓存时。

缓存对象仍然保存在内存字典里。

对于一个长期运行的桌面应用，这会让大量历史预览和来源数据逐渐积累。

建议增加：

- 定期清理过期缓存。
- 最大缓存条目数量。
- 最大缓存内存占用。
- 项目权限变化后的缓存失效。
- 成功提交后的缓存释放策略。

第一版可以先设置 50 个预览、128 MB 内存上限，后续根据真实使用情况调整。

---

## 🟠 P1-4：画布自动保存仍有丢失修改的风险

位置：

- [Canvas.tsx:298](/Users/jiafan/Documents/jf/ContextManger/apps/desktop/src/pages/Canvas.tsx#L298)
- [App.tsx:24](/Users/jiafan/Documents/jf/ContextManger/apps/desktop/src/App.tsx#L24)

当前画布已经实现了 1.5 秒延迟自动保存、版本冲突提示以及部分切换保护。

但是主导航切换页面时，直接通过 `setPage` 卸载 Canvas 组件。

可能出现下面的情况：

```text
用户拖动节点
    ↓
自动保存等待 1.5 秒
    ↓
用户立即点击 History
    ↓
Canvas 组件卸载
    ↓
定时器被清除
    ↓
修改没有保存
```

这是静态代码审查发现的风险，还需要桌面端实际操作复现。

另外，当前 `previewStale` 主要依据已保存的画布版本和生成选项判断。本地刚修改、尚未自动保存的短暂时间内，旧预览可能仍允许提交。

建议把画布的未保存状态提升到应用级别统一管理，切换页面前等待保存或者提示用户，并在画布发生编辑时立即禁用旧预览提交。

---

# 四、这次开发中做得比较好的地方

## 1. Memory Engine 的改进非常明显

现在已经具备：

- 提取范围选择。
- 起止事件校验。
- 固定记忆提取清单。
- 来源变化检测。
- 远程授权撤销处理。
- 批次缓存复用。
- 后台任务恢复。
- Token 消耗预估。

这套基础已经能够支持后续更智能的记忆提取。

## 2. 画布开始具备实际产品形态

上一轮 Review 时，添加事件选段还需要手动输入 Event ID。

这次已经增加了：

- History 向画布传递选段。
- 拖拽添加来源。
- Unicode 文本区间处理。
- 来源搜索。
- 画布自动保存。
- 冲突另存副本。
- 目标 Agent 选择。
- 模型和严格 Token 模式。
- 预览失效提示。

方向是正确的。接下来应该集中精力测试真实交互中的边界情况。

## 3. MCP 逐渐成为有价值的产品入口

现在新增了分页记忆检索 `search_memories_page`，工具集合已经扩展到 19 个，README 中原来的 18 个工具说明也需要同步更新。

另外，我比较认可以下设计：

- 每次工具调用重新读取权限策略。
- 游标绑定授权范围。
- 历史快照来源校验。
- 项目过滤下推到数据库查询。
- 支持指定模型的严格预算预览。

## 4. 开始建立质量评测体系

新增的 [test_quality_eval.py](/Users/jiafan/Documents/jf/ContextManger/tests/integration/test_quality_eval.py) 是这次很有价值的改进。

记忆系统未来的竞争力，很大程度上取决于记忆质量、召回准确率和历史信息的可信程度。

持续积累质量测试样本会非常重要。

---

# 五、从长期架构来看，我还有三个建议

## ① 开始拆分过大的业务模块

当前几个核心 Python 文件和 Canvas 页面越来越大。

后续建议逐渐调整为：

```text
services/core/
├── memory_engine/
│   ├── extraction.py
│   ├── selection.py
│   ├── conflict.py
│   ├── review.py
│   ├── retrieval.py
│   └── jobs.py
│
├── canvas_engine/
│   ├── graph.py
│   ├── resolver.py
│   ├── ranges.py
│   └── validation.py
│
├── context_engine/
│   ├── evidence.py
│   ├── budget.py
│   ├── compression.py
│   ├── renderer.py
│   └── snapshot.py
│
└── mcp/
    ├── server.py
    ├── policy.py
    ├── pagination.py
    └── tools/
```

尤其是 Memory Engine 和 MCP Server，建议在下一次大型功能开发前逐步拆分，避免后续权限判断和业务逻辑不断交织。

## ② 建立统一的上下文生成流程

现在画布合并、任务上下文、记忆提取、Token 预算之间仍存在一些重复的来源处理逻辑。

未来可以统一为：

```mermaid
flowchart TD
    A[Session / Memory / Canvas] --> B[来源解析]
    B --> C[权限与作用域检查]
    C --> D[事件区间合并与排除]
    D --> E[记忆有效性检查]
    E --> F[证据绑定]
    F --> G[优先级排序]
    G --> H[Token 预算与压缩]
    H --> I[一致性验证]
    I --> J[Context Package]
    J --> K[Desktop]
    J --> L[MCP]
    J --> M[Markdown / JSON]
```

所有入口共用这一条处理流程，可以减少大量目前出现的边界问题。

## ③ 注意项目的 Git 交付完整性

我检查工作区时发现，目前仍有一些关键文件没有被 Git 跟踪，例如：

- `services/core/llm/policy.py`
- `apps/desktop/src/navigation.ts`
- `apps/desktop/src/utils/`
- `tests/fixtures/quality/`
- `tests/integration/test_quality_eval.py`

这些文件已经参与了当前功能实现或测试。

如果只提交已跟踪文件的修改，其他机器拉取代码后可能无法正常运行。

另外，之前制作的预告片也还在未跟踪的 `media/` 目录，建议单独决定是否随源码仓库发布。

---

# 六、下一轮开发优先级

| 顺序 | 改进任务 | 优先级 |
|---|---|---|
| 1 | 画布 Event 区间级排除 | P0 |
| 2 | Handoff 原子事务保存 | P0 |
| 3 | 远程提取预览与提交范围一致 | P0 |
| 4 | Agent 数据与本地审计数据分离 | P1 |
| 5 | 画布切换页面防止丢失修改 | P1 |
| 6 | 上下文生成指纹完善 | P1 |
| 7 | 预览缓存回收与资源限制 | P1 |
| 8 | 核心业务模块拆分 | P2 |
| 9 | 真实任务质量与性能评测 | P2 |

# 七、我的总体判断

**这个项目已经逐渐从功能原型进入可以长期自用的 Alpha 阶段。**

现在距离你最初设想的产品已经很近了。接下来我更建议关注三个问题：

- 用户排除的信息，是否真的不会出现在交接内容中？
- 用户确认的记忆，是否真的不会被错误理解或覆盖？
- 用户交给下一个 Agent 的内容，是否真的与自己看到的预览一致？

这三个问题解决之后，我认为就可以开始规划 v0.6 的语义检索、智能召回和主动上下文推荐了。

本次 Review 没有修改业务代码。已完成自动化测试、前端构建及临时数据库模拟验证，尚未进行完整桌面交互测试、真实远程模型评测和长期运行压力测试。