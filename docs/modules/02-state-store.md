# 模块 04 · 数据模型与状态存储（State & Store）

> 对应 tasks.md：M2
> 在系统中的位置：**横切关注点**，被 Runner / Loop / Gateway / Executor 共同读写

## 1. 这个模块是做什么的

定义全系统共用的核心数据结构，并提供它们的持久化存储：

- **数据模型**（内存）：`Message` / `ToolCall` / `AgentState` / `RunContext` / `Budget` …
- **状态存储**（SQLite）：`runs` / `steps` / `tool_calls` 三张表。
- **Trace 文件**（JSONL）：每步一行，按 run_id 分片。

## 2. 为什么需要它

### 2.1 为什么要显式数据模型

如果消息和工具调用只是 dict 到处传递：
- 字段名错了不会报错；
- Provider 之间结构差异会污染 Loop；
- 无法统一做 token 估算、序列化、mask。

把结构**固化**在 Pydantic 模型里，全系统就有了"共同语言"。Provider 适配层把各家差异在边界处吃掉，内部永远只有这一套模型。

### 2.2 为什么要持久化到 SQLite

Agent 的三个**刚需能力**都依赖外部持久化：

1. **可恢复**：进程崩溃 / Ctrl+C / 电脑关机后能从断点继续。
2. **可回放**：事后 debug、对 prompt 做 AB、做成本分析。
3. **父子 Agent 关联**：子 run 的结果要回填给父 run，天然是跨进程/跨时段的。

内存结构活不过进程；文件不够结构化；选 SQLite 是**零运维 + 有查询能力**的最佳平衡。

### 2.3 为什么 SQLite + JSONL 并存

- **SQLite = 真相源**：查询、恢复、聚合（"所有 PAUSED 的 run"、"今天花了多少钱"）靠它。
- **JSONL = 只增档案**：顺序回放、流式写入、崩溃安全、适合冷归档。

两者用途不重叠，没有冗余的担忧。

## 3. 核心逻辑

### 3.1 关键数据模型（逻辑视角）

```
RunContext   ─── 一次 run 的全部状态
  ├─ run_id, parent_run_id
  ├─ task, strategy, state, iteration
  ├─ messages: [Message]            ← Loop 的工作内存
  ├─ pending_tool_calls             ← 断点恢复的关键
  ├─ budget (tokens/usd/time/iter)
  └─ token_used, cost_usd

Message      ─── LLM 对话的一条
  ├─ role ∈ {system, user, assistant, tool}
  ├─ content
  ├─ tool_calls (assistant 才有)
  └─ tool_call_id (tool 回填时用)

ToolCall     ─── 一次工具调用
  ├─ id, name, arguments
  ├─ status ∈ {pending, running, success, error, skipped}
  ├─ result / error
  └─ started_at / ended_at

AgentState   ─── 状态机枚举（见模块 07）
```

### 3.2 存储映射

```
runs         一行 = 一次 run 的元数据（task、strategy、state、成本、最终答案、开始/结束时间）
steps        一行 = Loop 中的一次状态转移（payload_json 带快照）
tool_calls   一行 = 一次具体工具调用（便于单独查"哪些工具最容易失败"）
```

### 3.3 读写时机

| 时机 | 写入 |
| --- | --- |
| Runner.start | `runs` 插入初始行 |
| 状态转移 | `steps` 追加一行 + trace 追加一行 |
| LLM 响应 | `steps` 的 payload 里含 messages 快照 |
| 工具调用 | `tool_calls` 插入 pending 行 → 完成时 update |
| Run 结束 | `runs` 更新 state / final_answer / cost |

### 3.4 恢复逻辑

```
resume(run_id):
  runs.load(run_id)        → 拿到 strategy/budget/task
  steps.last(run_id)       → 拿到最后一次 state + messages 快照
  tool_calls.where(run_id, status='pending')
                           → 如果有未完成的工具调用
  组装 RunContext(state=last_state, messages=last_snapshot, pending=...)
  交还 Runner → Loop 续跑
```

**关键原则**：恢复永远基于 `steps` 表里的**最后一次完整快照**，不依赖 JSONL，不依赖增量重放。这样恢复逻辑是 O(1) 的。

## 4. 输入 / 输出 / 职责边界

| 管 | 不管 |
| --- | --- |
| 数据结构定义、序列化、SQLite schema、读写时机 | 业务语义（怎么转移状态、怎么生成消息）、查询展示（由 CLI 渲染） |

## 5. 与其他模块的关系

```
        ┌── Runner（创建 run、收尾）
Store ──┼── Agent Loop（每步 checkpoint）
        ├── LLM Gateway（写 token 用量）
        └── Tool Executor（写工具调用记录）
```

注意方向：**所有写入都是模块主动调用 Store**，Store 自己不反向调任何人。

## 6. 关键设计决策

| 决策 | 为什么 |
| --- | --- |
| 消息体不做 diff / 增量，直接整段 snapshot | 逻辑简单；SQLite 压缩后代价可接受；避免恢复歧义 |
| `tool_calls` 独立一张表而不是 embed 在 steps | 单独查询工具成功率、失败原因时非常方便 |
| 超大 observation（工具返回）落磁盘，表中仅存引用 | 避免 SQLite 行膨胀；避免拖累 messages 加载速度 |
| `RunContext` 内存可变，Store 落盘不可变 | 进程内追求效率，磁盘上追求真相源；每次 checkpoint 写新 step 即可 |
| 不用 ORM 的复杂功能（SQLModel 最小子集） | 表结构简单，避免 migration 复杂度 |

## 7. 常见疑问

**Q: 为什么不用 Redis / 文件 pickle？**
A: Redis 需要额外部署，违背"本地单进程"初衷；pickle 不可查、不跨版本。SQLite 是甜点。

**Q: 消息快照这么多，磁盘会不会爆？**
A: 按 run 分片 + 定期清理过期 run（`agent runs prune --older=30d`）；单次 run 通常在 MB 级。

**Q: 多进程同时跑多个 run 会不会互相冲突？**
A: SQLite WAL 模式下多进程并发读 OK，写竞争由每个 run 单独写自己的行解决。同一 run 不允许同时被两个进程持有（Runner 启动时加文件锁）。
