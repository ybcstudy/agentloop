# 本地 Agent 系统 - 设计文档（Design）

> 对应需求：`requirements.md`
> **本文件核心聚焦在 §4 Agent 执行循环设计**

## 1. 技术选型

| 维度 | 选型 | 理由 |
| --- | --- | --- |
| 语言 | Python 3.10+ | asyncio 生态 + 最完整的 LLM SDK |
| 异步模型 | asyncio | 工具并发、流式 IO 天然契合 |
| CLI | Typer + Rich | 类型安全 + 美观的 trace 渲染 |
| HTTP | httpx[http2] | 同步/异步统一，SSE 支持良好 |
| 配置 | Pydantic v2 + YAML | 结构校验 + 多 provider 配置 |
| 持久化 | SQLite + SQLModel | 零运维，run/step 表 |
| 日志 | loguru（JSONL sink） | trace 可机读 |

---

## 2. 顶层架构

```mermaid
graph TB
    CLI[CLI / SDK] --> Runner[Run Manager]
    Runner --> Loop[Agent Loop 执行循环 ★]
    Loop --> LLM[LLM Gateway]
    Loop --> Tools[Tool Executor]
    Loop --> Ctx[Context Manager]
    Loop --> Store[State Store]

    LLM --> OpenAI[OpenAI Provider]
    LLM --> Claude[Anthropic Provider]
    LLM --> Compat[OpenAI-Compatible Provider]

    Tools --> Registry[Tool Registry]
    Tools --> Sandbox[Sandbox & Approval]

    Store --> SQLite[(SQLite)]
    Store --> Trace[JSONL Trace]
```

---

## 3. 核心数据模型

```python
class Role(str, Enum):
    SYSTEM = "system"; USER = "user"; ASSISTANT = "assistant"; TOOL = "tool"

class ToolCall(BaseModel):
    id: str                         # provider 返回的 call_id
    name: str
    arguments: dict                 # 已解析为 dict
    status: Literal["pending","running","success","error","skipped"]
    result: str | None = None
    error: str | None = None
    started_at: float | None = None
    ended_at: float | None = None

class Message(BaseModel):
    role: Role
    content: str | None = None
    tool_calls: list[ToolCall] = []     # assistant 消息才有
    tool_call_id: str | None = None     # tool 消息回填
    meta: dict = {}                     # tokens、latency 等

class AgentState(str, Enum):
    IDLE = "idle"
    THINKING = "thinking"               # 等待 LLM
    AWAITING_APPROVAL = "awaiting_approval"
    ACTING = "acting"                   # 工具执行中
    OBSERVING = "observing"             # 工具结果回填
    COMPRESSING = "compressing"         # 上下文压缩
    HITL = "hitl"                       # 等待用户输入
    DONE = "done"
    FAILED = "failed"
    PAUSED = "paused"                   # Ctrl+C / resume 断点

class RunContext(BaseModel):
    run_id: str
    task: str                           # 原始任务
    strategy: Literal["react","function_calling","plan_execute"]
    messages: list[Message]
    state: AgentState
    iteration: int
    token_used: int
    budget: Budget
    pending_tool_calls: list[ToolCall] # 中断时尚未执行的
    started_at: float
    parent_run_id: str | None = None   # 子 Agent
```

---

## 4. Agent 执行循环设计 ★

### 4.1 顶层状态机

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> THINKING: start(task)
    THINKING --> DONE: final_answer
    THINKING --> AWAITING_APPROVAL: has tool_calls & needs_approval
    THINKING --> ACTING: has tool_calls & auto_approve
    AWAITING_APPROVAL --> ACTING: user approve
    AWAITING_APPROVAL --> HITL: user edit/deny
    ACTING --> OBSERVING: all tools finished
    OBSERVING --> COMPRESSING: ctx > threshold
    OBSERVING --> THINKING: ctx ok
    COMPRESSING --> THINKING
    THINKING --> HITL: ask_user tool
    HITL --> THINKING: user replied
    THINKING --> FAILED: budget_exceeded / max_iter / fatal
    ACTING --> FAILED: tool_fatal
    THINKING --> PAUSED: SIGINT
    ACTING --> PAUSED: SIGINT
    PAUSED --> THINKING: resume
    DONE --> [*]
    FAILED --> [*]
```

每一次状态转移都会写一条 `step` 记录到 SQLite 与 JSONL trace。

### 4.2 主循环伪代码

```python
async def run(ctx: RunContext):
    while True:
        _transition(ctx, THINKING)

        # ---- 1. 预处理：上下文压缩 ----
        if context_manager.should_compress(ctx):
            _transition(ctx, COMPRESSING)
            await context_manager.compress(ctx)

        # ---- 2. 预算与迭代检查 ----
        if ctx.iteration >= cfg.max_iterations:
            return _fail(ctx, "max_iterations")
        if ctx.token_used >= ctx.budget.max_tokens:
            return _fail(ctx, "token_budget_exceeded")

        # ---- 3. 调 LLM ----
        assistant_msg = await llm.chat(
            messages = ctx.messages,
            tools    = registry.schemas(),
            stream   = True,
        )
        ctx.messages.append(assistant_msg)
        _persist_step(ctx, assistant_msg)

        # ---- 4. 终止？ ----
        if not assistant_msg.tool_calls:
            if _looks_final(assistant_msg) or strategy == "react" and "FINAL:" in assistant_msg.content:
                return _done(ctx, assistant_msg.content)
            # 无 tool_call 且非 final → 注入 reminder 继续
            ctx.messages.append(_nudge_message())
            continue

        # ---- 5. 审批 ----
        calls = assistant_msg.tool_calls
        if any(_is_dangerous(c) for c in calls) and not cfg.auto_approve:
            _transition(ctx, AWAITING_APPROVAL)
            decision = await approval.ask(calls)
            _apply_decision(calls, decision)  # approve / deny / edit

        # ---- 6. 并行执行 ----
        _transition(ctx, ACTING)
        ctx.pending_tool_calls = calls
        results = await executor.run_parallel(calls, timeout=cfg.tool_timeout)
        ctx.pending_tool_calls = []

        # ---- 7. 观察 ----
        _transition(ctx, OBSERVING)
        for call, res in zip(calls, results):
            ctx.messages.append(Message(
                role=Role.TOOL,
                tool_call_id=call.id,
                content=_format_observation(res),
            ))
            if res.is_error:
                failures.increment(call.name)
                if failures.consecutive(call.name) >= cfg.max_tool_retries:
                    _transition(ctx, HITL)
                    await hitl.escalate(call, res)

        ctx.iteration += 1
```

### 4.3 三种执行策略

所有策略共享上面的状态机，差异集中在 **Prompt + 如何判定 final**。

| 策略 | 何时用 | 关键差异 |
| --- | --- | --- |
| `function_calling`（默认） | 现代模型（GPT-4o / Claude 3.5+） | 依赖原生 `tool_calls` 字段；final = 无 tool_calls 的 assistant 消息 |
| `react` | 弱模型 / 无原生工具能力 | Prompt 要求输出 `Thought: … / Action: … / Action Input: …` 文本，parser 解析；`Final Answer:` 为终止 |
| `plan_execute` | 超长任务 / 多步骤确定性任务 | 先 LLM 产出 `Plan = [step1, step2…]` 存入 RunContext，再逐步执行；每步产出写回 plan 状态 |

策略通过 `strategy_registry.get(name)` 注入不同的 `prompt_builder` 与 `output_parser`，主循环不变。

### 4.4 工具并发执行

- 同一轮 LLM 返回多个 `tool_calls` 时，用 `asyncio.gather` 并发，`max_concurrency` 可配置。
- 对**同一文件**的写操作加互斥锁（按 resolved path）。
- 对有 IO 副作用的工具，在 schema meta 标记 `side_effect: true`；未来可据此自动串行化。
- 超时 → 返回 `ToolError(kind="timeout")` 而不是抛异常，交给 LLM 纠错。

### 4.5 错误处理分层

```
工具异常
  ├── 参数错误（Schema 不通过） → 直接回 {error: "invalid_arguments", hint}，不消耗失败计数
  ├── 运行时错误（文件不存在等） → 回 {error}，失败计数 +1
  ├── 超时                        → 回 {error: "timeout"}，失败计数 +1
  └── 致命错误（沙箱拒绝等）      → 回 {error, fatal:true}，立即升级 HITL

LLM 异常
  ├── 429 / 5xx / 网络             → 指数退避重试 (cfg.llm_retries)
  ├── 输出格式错误（ReAct 模式）   → 注入 format reminder 重试 1 次
  └── 连续失败 → FAILED
```

### 4.6 上下文管理（Context Manager）

- 跟踪每条 message 的 token 估算（provider 返回或 tiktoken 估算）。
- 触发条件：`total_tokens > model_window * 0.75`。
- 压缩策略：
  1. 保留 system prompt + 最近 K 轮（K 可配）原文。
  2. 中间部分按"阶段"摘要：`已完成的动作清单 + 关键发现 + 中间产物路径`。
  3. 摘要本身作为一条 `system` 消息插入。
- 特殊：`tool` 消息中超大 observation 单独截断并存磁盘，用 `[truncated: see file://…]` 占位。

### 4.7 中断与恢复

- 捕获 `SIGINT`：设置 `ctx.state = PAUSED`，等待当前 LLM/tool 调用返回后落盘，保存 `pending_tool_calls`。
- `agent resume <run_id>`：从 SQLite 载入 RunContext → 若有 pending_tool_calls 未执行则直接跳到 ACTING；否则进入 THINKING。
- 每一步（THINK/ACT/OBSERVE）结束都 checkpoint，保证即使进程被 kill 也能恢复到最后一个稳定点。

### 4.8 人工介入（HITL）

两种触发方式：
1. **主动**：LLM 调用 `ask_user` 工具 → 工具实现即是 CLI 阻塞提示，用户输入作为 result 返回。
2. **被动**：工具连续失败 / 审批被拒 / 预算告警 → 进入 HITL，用户可选 `retry` / `skip` / `edit args` / `abort`。

HITL 响应以特殊 `user` 消息（`meta.source = "hitl"`）追加到 messages，LLM 续跑。

### 4.9 子 Agent

- 内置工具 `spawn_subagent(task, tools_whitelist?, budget?)`：
  - 新建 RunContext（`parent_run_id` 指向父 run）。
  - 独立 messages，独立预算。
  - 返回 `{run_id, final_answer, summary}` 作为父 Agent 的 observation。
- 递归深度通过 `cfg.max_subagent_depth` 限制。

### 4.10 成本与预算

```python
class Budget(BaseModel):
    max_iterations: int = 20
    max_tokens: int = 200_000           # 一次 run 的累计 token
    max_usd: float | None = None
    max_wall_seconds: int = 600
```

超限即 FAILED，原因写入 run 记录。每次 LLM 调用结束记录 `prompt_tokens / completion_tokens / latency_ms`，根据 `model_pricing.yaml` 估算美元。

---

## 5. LLM Gateway

### 5.1 统一接口

```python
class LLMProvider(Protocol):
    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
        stream: bool,
    ) -> AsyncIterator[LLMChunk]: ...
```

内部把 `Message/ToolCall` → provider 原生格式 → 响应归一化回 `Message`。

### 5.2 Provider 适配要点

| Provider | tool 字段 | 差异处理 |
| --- | --- | --- |
| OpenAI | `tools` / `tool_calls` | 直通 |
| Anthropic Claude | `tool_use` / `tool_result` block | 需按 content-block 拼装 |
| OpenAI 兼容（DeepSeek/Qwen/Moonshot/Ollama） | 与 OpenAI 一致 | 仅改 base_url |

### 5.3 重试与限流
- `tenacity`：指数退避，针对 `429/502/503/504/ReadTimeout/ConnectError`。
- 全局 `asyncio.Semaphore` 控制并发调用数。

---

## 6. 工具系统

### 6.1 注册

```python
@tool(name="edit_file", description="原地修改文件（基于 find/replace）", side_effect=True, dangerous=True)
async def edit_file(path: str, find: str, replace: str) -> str:
    sandbox.check_path(path)
    ...
```

- schema 自动由签名 + docstring 生成（走 `pydantic.TypeAdapter`）。
- `dangerous=True` 触发审批。

### 6.2 执行器
- `ToolExecutor.run_parallel(calls)`：内部 asyncio task，捕获异常 → `ToolResult`。
- 超时用 `asyncio.wait_for`。
- 未来接 MCP：`MCPToolAdapter(server_url)` 注册为一批工具。

---

## 7. 持久化与 Trace

```sql
CREATE TABLE runs (
  run_id TEXT PRIMARY KEY, parent_run_id TEXT,
  task TEXT, strategy TEXT, state TEXT,
  started_at INTEGER, ended_at INTEGER,
  token_used INTEGER, cost_usd REAL,
  final_answer TEXT, error TEXT
);
CREATE TABLE steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT, iteration INTEGER,
  state TEXT,                         -- THINKING/ACTING/...
  payload_json TEXT,                  -- 该步完整内容
  created_at INTEGER
);
CREATE TABLE tool_calls (
  call_id TEXT PRIMARY KEY, run_id TEXT,
  name TEXT, arguments_json TEXT,
  status TEXT, result TEXT, error TEXT,
  started_at INTEGER, ended_at INTEGER
);
```

JSONL trace 每行一个 step，供 `agent trace <run_id>` 重放。

---

## 8. 配置示例

```yaml
# ~/.local-agent/config.yaml
provider: openai
model: gpt-4o-mini
providers:
  openai:
    base_url: https://api.openai.com/v1
    api_key: ${OPENAI_API_KEY}
  claude:
    base_url: https://api.anthropic.com
    api_key: ${ANTHROPIC_API_KEY}
  deepseek:
    base_url: https://api.deepseek.com/v1
    api_key: ${DEEPSEEK_API_KEY}

agent:
  strategy: function_calling          # react | plan_execute
  max_iterations: 20
  max_tool_retries: 3
  tool_timeout: 60
  max_tool_concurrency: 4
  context_compress_ratio: 0.75
  recent_k_messages: 8

budget:
  max_tokens: 200000
  max_usd: 2.0
  max_wall_seconds: 600

security:
  auto_approve: false
  workspace_root: .
  shell_blacklist: ["rm -rf /", "mkfs", "format "]

logging:
  level: INFO
  trace_file: ~/.local-agent/traces/{run_id}.jsonl
```

---

## 9. 时序图：一次完整执行

```mermaid
sequenceDiagram
    participant U as User
    participant R as Runner
    participant L as LLM Gateway
    participant E as Tool Executor
    participant S as Store
    U->>R: agent run "读 test.cpp 生成 README"
    R->>S: create run
    loop until done/failed
        R->>L: chat(messages, tools)
        L-->>R: assistant(tool_calls=[read_file, ...])
        R->>S: step(THINKING)
        R->>E: parallel exec tool_calls
        E-->>R: results
        R->>S: step(ACTING + results)
        Note over R: observations 回填
    end
    R->>S: finalize run (cost, tokens)
    R-->>U: final answer
```

---

## 10. 目录结构

```
local-agent/
├── src/local_agent/
│   ├── cli.py
│   ├── config.py
│   ├── runner.py               # Run Manager
│   ├── agent/
│   │   ├── loop.py             # ★ 主循环（§4.2）
│   │   ├── state.py            # AgentState / RunContext
│   │   ├── strategies/
│   │   │   ├── function_calling.py
│   │   │   ├── react.py
│   │   │   └── plan_execute.py
│   │   ├── context_manager.py  # 压缩
│   │   ├── approval.py         # 审批
│   │   └── hitl.py
│   ├── llm/
│   │   ├── base.py
│   │   ├── openai.py
│   │   ├── anthropic.py
│   │   └── compat.py
│   ├── tools/
│   │   ├── registry.py
│   │   ├── executor.py
│   │   ├── builtin/…
│   │   └── loader.py
│   ├── memory/
│   │   ├── store.py
│   │   └── trace.py
│   ├── security/{sandbox,blacklist}.py
│   └── spec/{templates,commands}.py
├── plugins/
└── tests/
```

---

## 11. 测试策略
- **单元**：状态机转移（用 fake LLM / fake Tool）、context 压缩、approval 决策、parser。
- **契约**：每个 Provider 适配层用 VCR 录制真实响应回放。
- **集成**：端到端跑 `read_file + write_file` 任务；故意让 `write_file` 失败 3 次验证 HITL。
- **崩溃恢复**：跑到一半 kill 进程，`resume` 后能跑完。

---

## 12. 扩展点
- **MCP 协议**：`tools/loader.py` 增加 MCP 客户端，远端工具挂载为本地 tool。
- **Agent-as-Tool**：已内置 `spawn_subagent`，为多 Agent 协同打基础。
- **Web UI**：Runner / Store 已与 CLI 解耦，未来可直接 FastAPI。
