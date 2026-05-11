# 从 0 到 1 做一个 Agent —— 基于 agentloop 的入门教程

> 面向对象：听过 "AI Agent"、会写基本 Python，但不知道从哪下手的新手。
> 学完收获：亲手拆解一个可跑的 Agent 项目（本仓库 agentloop），理解每一块是干嘛的、为什么要有、代码怎么组织。
> 阅读方式：从头到尾读一遍建立全景，再把每一节对应的源码文件打开对照。

---

## 0. 先问三个问题

在动手写代码之前，请先把这三个问题想清楚。它们是整个项目的"灵魂"，后面每一个模块都是在回答其中之一。

### Q1：什么是 Agent？

一句话：**让大模型（LLM）能"调工具、看结果、再决定下一步"的循环程序**。

普通聊天机器人只能"一问一答"：你问 → 它答 → 结束。
Agent 多了一个循环：**你给目标 → 它思考 → 调工具 → 看到结果 → 再思考 → 再调工具 → ...直到任务完成**。

### Q2：Agent 为什么需要一个"框架"？

因为要让 LLM 真正能干活，你得自己处理一堆麻烦事：

| 痛点 | 你必须自己实现的 |
|---|---|
| LLM 返回 JSON 里喊"调 fs.read"，怎么真的去读文件？ | **工具系统**（注册、调用、并发） |
| 如果它调了 `rm -rf /` 怎么办？ | **安全层**（沙箱、白名单、人工审批） |
| 跑了 100 轮还没停，烧了一堆钱怎么办？ | **预算守护** |
| 上下文满了塞不下了怎么办？ | **上下文压缩** |
| 崩了要能看到当时在想啥怎么办？ | **状态存储 + 日志追踪** |
| 换成 Claude / DeepSeek 就要重写？ | **LLM Gateway 抽象** |

agentloop 就是把这些"必须实现的"打包成一个可复用的小框架。

### Q3：学完这个项目你能做什么？

- 能看懂任何开源 Agent 项目（AutoGPT、LangChain Agent、Claude Code 等）的核心实现
- 能在自己的业务里嵌一个 Agent（比如让它自动改代码、读数据库、写报表）
- 能自己做魔改：加新工具、换策略、接私有模型

---

## 1. 整体架构：一张图看懂

```
┌────────────┐
│    CLI     │   入口：alp run "帮我读README并总结"
└─────┬──────┘
      │
┌─────▼───────────────────────────────────────────────────────────┐
│                      AgentRunner  (核心)                        │
│   状态机: THINKING → ACTING → OBSERVING → ...                   │
│   顺便管：预算 · 审批 · 压缩 · 中断恢复                           │
└──┬──────────┬──────────┬─────────┬────────────┬─────────────────┘
   │          │          │         │            │
┌──▼──┐  ┌───▼───┐  ┌───▼──┐  ┌───▼───┐  ┌────▼────┐
│ LLM │  │ Tools │  │Safety│  │ Store │  │ Strategy│
│ GW  │  │ +Exec │  │      │  │+Trace │  │         │
└─────┘  └───────┘  └──────┘  └───────┘  └─────────┘
```

**一句话记住它们的分工**：

- **LLM Gateway**：我问大模型一个问题，不管你后面接的是 OpenAI/Claude/DeepSeek，我都统一调用。
- **Tools**：定义一堆 Agent 能用的"函数"（读文件、跑 shell ...），并且能并发执行。
- **Safety**：防止 Agent 干坏事（跑出工作区、执行危险命令）。
- **Store + Trace**：把每一步发生了什么存进 SQLite 和 JSONL，方便回看。
- **Strategy**：决定这个 Agent "用什么姿势思考"（三种姿势：直接调工具 / 先 Thought 再 Action / 先 Plan 再 Execute）。
- **AgentRunner**：把上面所有人串起来，一轮一轮地跑。

---

## 2. 技术栈清单（先搞清楚每个依赖干嘛）

看 [pyproject.toml](file:///c:/Users/25459/Desktop/测试/agent-project/pyproject.toml)：

```toml
dependencies = [
  "typer",          # 写 CLI 的神器，比 argparse 爽 10 倍
  "rich",           # 终端彩色输出、表格、Markdown 渲染
  "httpx",          # 异步 HTTP 客户端（调用 OpenAI API）
  "pydantic",       # 数据校验+序列化，取代 dataclass
  "PyYAML",         # 读 yaml 配置
  "loguru",         # 比 logging 好用 100 倍的日志
  "tenacity",       # 自动重试（API 429 时很有用）
  "python-dotenv",  # 读 .env 里的 API Key
]
```

> 🎯 **新手提示**：如果你觉得依赖太多记不住，就记住 pydantic、httpx、typer 这三个——它们是现代 Python 项目的"铁三角"，很多项目都在用。

---

## 3. 从 0 开始一步步搭建

下面的顺序就是你自己从零实现一个 Agent 框架时**应该遵循的依赖顺序**——从最底层的数据定义，一层层往上。

### 第 1 步：先定义"消息"长什么样（[models.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/models.py)）

**这是整个项目的"普通话"**——所有模块之间传的都是这些数据结构。

核心只有四个类：

```python
# 消息（对应 LLM 对话里的一条）
class Message(BaseModel):
    role: Role                                    # system / user / assistant / tool
    content: Optional[str] = None
    tool_calls: list[ToolCall] = []               # 只有 assistant 消息可能有
    tool_result: Optional[ToolResult] = None      # 只有 tool 消息有

# LLM 让我们调的工具（还没执行）
class ToolCall(BaseModel):
    id: str                       # 唯一 id，用来和结果对应
    name: str                     # 比如 "fs.read"
    arguments: dict[str, Any]     # 比如 {"path": "README.md"}

# 工具执行完的结果
class ToolResult(BaseModel):
    tool_call_id: str             # 对应哪个 ToolCall
    name: str
    ok: bool = True               # 成功/失败
    content: str = ""             # 成功时的输出
    error: Optional[str] = None   # 失败时的错误
```

**⭐ 新手关键理解**：Agent 和 LLM 的整个"对话"就是一串 `Message`。assistant 说"我要调 fs.read"就是 `Message(role=assistant, tool_calls=[ToolCall(name="fs.read", ...)])`；你把文件读出来喂回去就是 `Message(role=tool, tool_result=ToolResult(content="..."))`。

然后定义**状态机**：

```python
class LoopState(str, Enum):
    IDLE = "idle"
    THINKING = "thinking"              # 正在问 LLM
    AWAITING_APPROVAL = "awaiting_approval"  # 危险工具等用户批准
    ACTING = "acting"                  # 正在跑工具
    OBSERVING = "observing"            # 把工具结果塞回消息
    COMPRESSING = "compressing"        # 上下文太长，正在压缩
    HITL = "hitl"                      # Human In The Loop，卡住求救
    PAUSED = "paused"                  # Ctrl-C 暂停
    DONE = "done"                      # 完工
    FAILED = "failed"                  # 失败
```

> 💡 状态机不是玄学。它只是把"这个循环跑到哪步了"显式写出来，方便后面可视化、调试、可中断。没有状态机，你的 Agent 就是一坨黑盒。

---

### 第 2 步：抽象 LLM 调用（[llm/](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/llm)）

**问题**：OpenAI 的请求格式、Claude 的请求格式、DeepSeek 的请求格式都不一样，我不想每加一家就改一遍循环代码。

**解法**：定义一个抽象基类，每家 Provider 各自实现。

#### 基类（[llm/base.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/llm/base.py)）

```python
class LLMProvider(ABC):
    @abstractmethod
    async def chat(self, messages: list[Message], tools=None, ...) -> ChatResponse: ...
    @abstractmethod
    def count_tokens(self, messages) -> int: ...
    @abstractmethod
    def context_window(self) -> int: ...
```

任何新 Provider 都要实现这三个方法。**输入是统一的 `list[Message]`，输出是统一的 `ChatResponse`**——上层根本不用关心具体是谁。

#### OpenAI 实现（[openai_provider.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/llm/openai_provider.py)）

这里只做两件事：

1. **格式翻译**：把内部 `Message` 转成 OpenAI 要的 JSON（`_to_openai_msgs`），把内部 `ToolSchema` 转成 OpenAI 要的 `function` 格式。
2. **发请求**：用 httpx POST `/chat/completions`，把返回再翻译回内部 `ChatResponse`。

```python
async def chat(self, messages, tools=None, ...) -> ChatResponse:
    payload = {"model": self.cfg.model, "messages": _to_openai_msgs(messages), ...}
    if tools:
        payload["tools"] = _to_openai_tools(tools)
    async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as client:
        resp = await client.post(f"{self.base_url}/chat/completions", ...)
    # 把 OpenAI 返回的 tool_calls 解析回内部 ToolCall
    tool_calls = [ToolCall(id=..., name=..., arguments=json.loads(...)) for ...]
    return ChatResponse(message=Message(...), usage=Usage(...), ...)
```

> 💡 这是一个典型的"适配器模式"（Adapter）。Anthropic 的实现 [anthropic_provider.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/llm/anthropic_provider.py) 结构几乎一样，只是翻译规则不同（Claude 把 system 单独放、tool 调用用 `tool_use` block 等）。

#### 网关（[gateway.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/llm/gateway.py)）

Gateway 就是一个"工厂 + 重试装饰器"：

```python
class LLMGateway:
    def __init__(self, cfg: Config):
        t = cfg.provider.type
        if t == "openai":      self.provider = OpenAIProvider(cfg.provider)
        elif t == "anthropic": self.provider = AnthropicProvider(cfg.provider)
        elif t == "openai_compat": self.provider = OpenAICompatProvider(cfg.provider)

    async def chat(self, messages, tools=None, ...):
        # 用 tenacity 包一层指数退避重试
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self.cfg.provider.max_retries),
            wait=wait_exponential(multiplier=1, min=1, max=10),
            retry=retry_if_exception_type((RateLimitError, LLMError)),
        ):
            with attempt:
                return await self.provider.chat(messages, tools, ...)
```

**上层只需要：`gateway.chat(messages, tools)`**，换 Provider 改一行配置就行。

---

### 第 3 步：工具系统（[tools/](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/tools)）

这是最有意思的模块。分三块：**装饰器 → 注册表 → 执行器**。

#### 装饰器：`@tool`（[decorator.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/tools/decorator.py)）

LLM 要调工具，必须知道工具"长啥样"（JSON Schema）。**手写 Schema 太烦**，所以用装饰器自动从函数签名生成。

```python
@tool("fs.read", side_effect="read", resource_key="fs")
async def fs_read(path: str, max_bytes: int = 64_000) -> str:
    """读取文本文件内容。path 必须位于工作区内。"""
    p = ensure_in_workspace(path)
    return p.read_bytes()[:max_bytes].decode("utf-8", errors="replace")
```

你只需要写个普通 async 函数，装饰器会：
1. 读函数签名 `(path: str, max_bytes: int = 64_000)` → 自动生成 `{"type":"object", "properties":{"path":{"type":"string"}, "max_bytes":{"type":"integer"}}, "required":["path"]}`
2. 读 docstring 当 description
3. 打包成 `ToolSchema`，注册到全局 `default_registry`

核心代码就这么几行：

```python
def _build_schema(fn):
    sig = inspect.signature(fn)
    props, required = {}, []
    for pname, param in sig.parameters.items():
        props[pname] = _py_type_to_schema(param.annotation)
        if param.default is inspect._empty:
            required.append(pname)
    return {"type":"object", "properties":props, "required":required}

def tool(name, description="", *, requires_approval=False, resource_key=None):
    def decorator(fn):
        schema = ToolSchema(name=name, description=description or fn.__doc__,
                            parameters=_build_schema(fn), requires_approval=requires_approval)
        default_registry.register(ToolEntry(schema=schema, fn=fn, resource_key=resource_key))
        return fn
    return decorator
```

> 🎯 **装饰器注释参数你要记住的**：
> - `side_effect`: `read` / `write` / `network` / `exec` —— 给 UI 或权限系统用
> - `requires_approval=True`: 调用前需要人工按 y 确认（见第 5 步）
> - `resource_key="fs"`: 多个工具共享这个 key 时**互斥执行**，避免同时写文件冲突

#### 注册表：[registry.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/tools/registry.py)

就是个 `dict[str, ToolEntry]`，没啥好说的。全局有个 `default_registry`，所有 `@tool` 都往它里面塞。

#### 执行器：[executor.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/tools/executor.py)

LLM 一次可能让我们调 3 个工具（并行 tool call），我们要**并发跑 + 超时保护 + 错误隔离 + 互斥控制**。

```python
class ToolExecutor:
    def __init__(self, registry, max_parallel=4, default_timeout_s=60):
        self._sem = asyncio.Semaphore(max_parallel)      # 全局并发数
        self._locks: dict[str, asyncio.Lock] = {}        # resource_key 互斥锁

    async def run_one(self, call: ToolCall) -> ToolResult:
        entry = self.registry.get(call.name)
        if entry is None:
            return ToolResult(ok=False, error=f"tool not found")

        async def _do():
            try:
                result = await asyncio.wait_for(
                    entry.fn(**call.arguments), timeout=self._timeout_s
                )
                content = str(result)
                if len(content) > 8000:               # 截断超长输出
                    content = content[:8000] + "...[truncated]"
                return ToolResult(ok=True, content=content, ...)
            except asyncio.TimeoutError:
                return ToolResult(ok=False, error=f"timeout")
            except Exception as e:
                return ToolResult(ok=False, error=f"{type(e).__name__}: {e}")

        async with self._sem:                         # 限并发
            lock = self._lock_for(entry.resource_key)
            if lock: async with lock: return await _do()  # 同资源互斥
            return await _do()

    async def run_many(self, calls):
        return await asyncio.gather(*[self.run_one(c) for c in calls])
```

> 💡 **错误永远不抛出**——而是包装成 `ToolResult(ok=False)`。这样 LLM 能"看到错误"并自我修正，而不是整个循环挂掉。

#### 内置工具

- [builtin/fs.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/tools/builtin/fs.py)：`fs.read` / `fs.write` / `fs.list` / `fs.delete`
- [builtin/shell.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/tools/builtin/shell.py)：`shell.exec`（受白黑名单保护）
- [builtin/meta.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/tools/builtin/meta.py)：`final_answer`（标记任务完成）、`think`（只记录思考不产生副作用）

**⭐ `final_answer` 这个工具最关键**：LLM 调用它 = 它觉得任务完成了。loop 看到 assistant 消息里没有 tool_calls（或者调的是 final_answer 然后下一轮没 tool_calls）就结束循环。

---

### 第 4 步：安全层（[security/](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/security)）

#### 路径沙箱（[sandbox.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/security/sandbox.py)）

不让 Agent 读写工作区之外的文件：

```python
def ensure_in_workspace(p: str | Path) -> Path:
    raw = Path(p)
    full = (raw if raw.is_absolute() else (_workspace / raw)).resolve()
    try:
        full.relative_to(_workspace)       # 核心：判断是否在 workspace 下
    except ValueError:
        raise PermissionError(f"path {full} escapes workspace {_workspace}")
    return full
```

关键是 `.resolve()`——会把 `../../etc/passwd` 这种路径穿越规范化，然后 `relative_to` 判断是不是在沙箱内。

shell 命令过滤同理：先黑名单（子串匹配，比如包含 "rm -rf" 直接拒）、再白名单（首 token 或前两个 token，比如 "git status" 要在白名单里）。

#### 人工审批（[approval.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/security/approval.py)）

工具带 `requires_approval=True` 时，执行前要让用户确认：

```python
class ConsoleApprover(Approver):
    async def approve(self, call: ToolCall) -> Decision:
        if self._approve_all: return "approve"
        self.console.print(f"⚠  Approval needed: {call.name}", call.arguments)
        choice = Prompt.ask("Approve?", choices=["y","n","A","q"], default="y")
        if choice == "A": self._approve_all = True; return "approve_all"
        if choice == "n": return "deny"
        if choice == "q": return "quit"
        return "approve"
```

加上 `--yes` 模式用的 `AutoApprover`（全部批准）。

---

### 第 5 步：状态存储（[store.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/store.py) & [trace.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/trace.py)）

#### SQLite 三表设计

```sql
runs       -- 每次 alp run 一条（目标、最终答案、总 usage 等）
steps      -- 每一轮一条（thought、tool_calls、tool_results）
messages   -- 每条消息一条（可以完整回放对话）
```

```python
class Store:
    def save_run(self, run): ...
    def save_step(self, step): ...
    def append_message(self, run_id, seq, msg): ...
    def steps_of(self, run_id): ...        # 看详情
    def list_runs(self, limit=50): ...     # alp history
```

#### JSONL Trace

Store 是**最终快照**，Trace 是**流式事件**。每发生一件事（`think.begin`、`think.end`、`approval.begin`、`observe` ...）就追加一行 JSON：

```python
class Trace:
    def emit(self, event: str, **fields):
        row = {"ts": time.time(), "event": event, **fields}
        self._fp.write(json.dumps(row, ensure_ascii=False) + "\n")
```

好处：**运行过程中挂掉也能从 jsonl 里回放出现场**。

---

### 第 6 步：执行循环 —— 核心中的核心（[loop/runner.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/loop/runner.py)）

前面 5 步都是"零件"，这一步是**发动机**。

#### 伪代码看懂主循环

```
while True:
    budget.tick_iteration()                  # 轮数+1，超上限抛异常
    budget.check_wall()                      # 超时就抛

    # ====== THINKING ======
    resp = gateway.chat(ctx.messages, tools) # 问 LLM
    assistant_msg = resp.message
    ctx.add(assistant_msg)                   # 加入对话历史
    budget.add_usage(resp.usage)             # 累计 token/成本

    if not assistant_msg.tool_calls:         # LLM 不想再调工具了 = 结束
        run.final_answer = assistant_msg.content
        state = DONE
        break

    # ====== AWAITING_APPROVAL ======
    need_approve = [c for c in tool_calls if c.requires_approval]
    if need_approve:
        denied = await ask_approval(need_approve)
        把被拒的工具从 tool_calls 移除，注入一条 ToolResult(ok=False, error="user denied")

    # ====== ACTING ======（并发执行）
    results = await executor.run_many(剩下的 tool_calls)

    # ====== OBSERVING ======
    for r in results:
        ctx.add(Message(role="tool", tool_result=r))    # 把结果塞回对话

    # ====== 额外检查 ======
    if 同名工具连续失败 ≥ hitl_fail_threshold: state = HITL, break
    if ctx.need_compress(): await ctx.compress(summarizer)   # 压缩历史
    if 用户按了 Ctrl-C: state = PAUSED, break
```

配合 [budget.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/loop/budget.py) 的**四维预算**：

```python
def tick_iteration(self):
    self.iteration += 1
    if self.iteration > self.cfg.max_iterations:  raise BudgetExceeded(...)

def add_usage(self, u):
    self.usage.add(u)
    if self.usage.total_tokens > self.cfg.max_tokens: raise BudgetExceeded(...)
    if self.usage.cost_usd > self.cfg.max_usd: raise BudgetExceeded(...)

def check_wall(self):
    if time.time() - self.started_at > self.cfg.max_wall_seconds: raise BudgetExceeded(...)
```

#### 上下文压缩（[context.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/loop/context.py)）

对话太长会超过 LLM 的 context window。策略是：**保留 system + 最近 N 轮 + 把中间旧消息让 LLM 自己总结成一段摘要**。

```python
def need_compress(self):
    used = self.count(self.messages)
    return used > int(self.context_window * 0.75)    # 默认超 75% 就触发

async def compress(self, summarizer):
    # 找到倒数第 N 个 user 消息的位置 keep_from
    to_summarize = self.messages[1:keep_from]        # 中间这些要压缩
    summary_text = await summarizer(to_summarize)    # 调 LLM 总结
    self.messages = [system] + [Message(role="system", content=f"[SUMMARY]\n{summary_text}")] + recent
```

---

### 第 7 步：策略（[strategies/](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/strategies)）

**"策略" = 决定 Agent 用什么姿势思考的 system prompt**。

代码极简，基类就一个方法：

```python
class Strategy(ABC):
    @abstractmethod
    def default_system_prompt(self) -> str: ...
```

三种现成策略：

| 策略 | system prompt 大意 |
|---|---|
| `function_calling` (默认) | 拿到目标就选工具调，错了就重试，完工调 `final_answer` |
| `react` | **每次调工具前先用 Thought 写一段推理**，工具返回叫 Observation |
| `plan_execute` | **首轮先给 Plan（3-7 步有序列表）**，之后 `Step k/N:` 标进度执行，发现偏差用 `Replan:` |

> 💡 策略本质上就是不同的 system prompt 模板。框架对三种策略"一视同仁"——runner 代码完全不用改。

---

### 第 8 步：配置加载（[config.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/config.py)）

典型的 pydantic BaseModel，分 5 大块：

```python
class Config(BaseModel):
    provider: ProviderConfig    # LLM 配置（type/model/api_key_env/...）
    budget: BudgetConfig        # 四维预算上限
    safety: SafetyConfig        # workspace/白黑名单/审批规则
    loop: LoopConfig            # 策略/并发数/压缩阈值
    logging: LoggingConfig
```

加载顺序（**后面的覆盖前面的**）：

1. 内置默认
2. `~/.agentloop/config.yaml`（全局）
3. `./agentloop.yaml`（项目）
4. `--config` 指定的文件
5. 环境变量（通过 `.env` 文件或 shell 导入）

核心函数：

```python
def load_config(extra_path=None, overrides=None):
    load_dotenv(".env", override=False)          # 先塞环境变量
    data = {}
    for p in [~/.agentloop/config.yaml, ./agentloop.yaml, extra_path]:
        if p.exists():
            data = _deep_merge(data, yaml.safe_load(open(p)))
    return Config(**data)
```

---

### 第 9 步：CLI 入口（[cli.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/cli.py)）

用 typer 写的命令树：

```
alp run "<goal>"     → 跑 Agent
alp history          → 列历史
alp show <run_id>    → 看某次详情
alp ls-tools         → 列工具
alp doctor           → 自检（API key 设了吗？workspace 在哪？）
alp spec req/design/tasks   → Spec 开发模式
alp version
```

`alp run` 的主体：

```python
def run(goal, strategy=None, ...):
    cfg = _bootstrap(config, workspace)                  # 配置 + 日志 + 沙箱
    store = Store(cfg.db_path())
    trace = Trace(cfg.logs_path() / "trace.jsonl")
    gateway = LLMGateway(cfg)
    approver = AutoApprover() if cfg.safety.auto_approve else ConsoleApprover()
    runner = AgentRunner(cfg, gateway, default_registry, store, trace, approver)

    req = RunRequest(goal=goal, strategy=strategy, ...)
    result = asyncio.run(runner.run(req))

    if result.final_answer:
        console.print(Markdown(result.final_answer))
```

`_bootstrap` 做三件事：加载配置、初始化日志、配置沙箱全局变量。

---

### 第 10 步：Spec 模式（[spec/mode.py](file:///c:/Users/25459/Desktop/测试/agent-project/src/agentloop/spec/mode.py)）—— 进阶

这是一个**三段闭环工作流**：

```
alp spec req "做个 todo cli"   → 生成 docs/spec/requirements.md
alp spec design                 → 读 req 生成 design.md
alp spec tasks                  → 读 design 生成 tasks.md
```

实现上就是对 AgentRunner 的薄封装：**设置特定 system prompt + 限制只能用 fs.read/fs.write/fs.list/think/final_answer + 强制 plan_execute 策略**。

```python
async def run_spec_stage(cfg, stage, topic=None):
    runner = AgentRunner(cfg, gateway, default_registry, store, trace, approver)
    req = RunRequest(
        goal=_build_goal(stage, topic),
        strategy="plan_execute",
        system_prompt=_prompt(stage),              # 针对 req/design/tasks 各有不同 prompt
        tools=["fs.read", "fs.write", "fs.list", "think", "final_answer"],
    )
    await runner.run(req)
```

> 💡 这告诉我们：**同一个 Runner + 不同 system prompt + 不同工具白名单 = 不同的"专家 Agent"**。这是"子 Agent"模式的雏形。

---

## 4. 一次完整运行的数据流

把前面所有模块串起来，看一次 `alp run "读 README.md 总结要点"` 发生了什么：

```mermaid
sequenceDiagram
    participant U as 用户
    participant CLI as cli.py
    participant R as AgentRunner
    participant G as LLMGateway
    participant E as ToolExecutor
    participant S as Store/Trace

    U->>CLI: alp run "..."
    CLI->>CLI: _bootstrap (加载配置/日志/沙箱)
    CLI->>R: runner.run(RunRequest)
    R->>S: save_run (初始化)
    loop 每轮迭代
        R->>G: chat(messages, tools)
        G-->>R: ChatResponse (含 tool_calls)
        alt 无 tool_calls
            R->>R: state=DONE, break
        else 有 tool_calls
            opt 需要审批
                R->>U: ConsoleApprover 问 y/n
                U-->>R: 决定
            end
            R->>E: run_many(tool_calls)
            E-->>R: list[ToolResult] (并发)
            R->>R: 把结果塞回 ctx.messages
            R->>S: save_step + append_message
        end
    end
    R->>S: save_run (最终状态)
    R-->>CLI: Run 对象
    CLI->>U: 渲染 final_answer
```

> **最关键的一轮**：`gateway.chat()` → 拿到 assistant 消息 → 解析出 tool_calls → `executor.run_many()` 并发执行 → 把 ToolResult 包成 tool 消息塞回 → 进入下一轮。这三件事就是 Agent 的本质。

---

## 5. 新手常见困惑 FAQ

**Q：LLM 怎么知道有哪些工具可用？**
A：每次 `gateway.chat()` 都会把所有工具的 JSON Schema（通过 `registry.all_schemas()`）传过去作为 `tools` 参数。OpenAI/Claude 都原生支持 function calling，会根据 schema 决定要不要调、调哪个、传什么参数。

**Q：`final_answer` 这个工具有什么特别？**
A：它本身啥也不干（就把参数返回）。但 LLM 被 system prompt 教育"完工时调 final_answer"——调完它一般下一轮就不再产生 tool_calls，循环自然退出。其实你也可以不用它，只要某一轮 assistant 消息没 tool_calls 就算完工。

**Q：如何让 Agent 跑我自己的工具？**
A：新建 `my_tools.py`：

```python
from agentloop.tools.decorator import tool

@tool("db.query", side_effect="read")
async def db_query(sql: str) -> str:
    """在业务数据库执行只读 SQL。"""
    rows = await my_db.execute(sql)
    return json.dumps(rows)
```

然后在启动前 `import my_tools` 就自动注册了（装饰器做的）。

**Q：Agent 一直跳不出循环烧钱怎么办？**
A：三道防线：
1. 配置 `budget.max_iterations` / `max_tokens` / `max_usd` / `max_wall_seconds`
2. HITL 阈值（同工具连续失败 N 次自动停）
3. Ctrl-C 中断立即 PAUSED

**Q：state 是怎么"保持"的？Agent 记住上一轮的事吗？**
A：靠 `ctx.messages` 这个列表。每轮 LLM 都拿到**完整的历史对话**（压缩后的），所以"记忆"就藏在消息里。状态机的 `state` 字段只是标记当前跑到哪步了。

**Q：并发工具调用会不会有竞态？**
A：会。所以 executor 用 `resource_key`：同 key 的工具共享一个 `asyncio.Lock`。比如所有 `fs.*` 工具共享 `resource_key="fs"`，同时调两个 `fs.write` 会串行执行。

---

## 6. 如果让你从 0 写，该按什么顺序？

参考本项目的模块编号（M1 → M9），就是作者建议的开发顺序：

| 序号 | 模块 | 产出物 | 验证方式 |
|---|---|---|---|
| M1 | config + logging | `load_config()` 能读 yaml，日志能打出来 | `alp doctor` |
| M2 | models + store + trace | 能 save/load 一条 Run/Step | 单元测试 |
| M3 | LLM Gateway + 1 个 Provider | 能 `await gateway.chat(messages)` 拿到回复 | 简单脚本打印结果 |
| M4 | Tools (decorator/registry/executor) + 内置 fs 工具 | `@tool` 能用，并发能跑 | 单测 |
| M5 | Safety (sandbox + approval) | 跑出 workspace 抛异常；require_approval 弹问 | 单测 |
| **M6** | **Loop (runner + budget + context)** | 状态机能跑通一次 | **端到端：问一个简单任务能 DONE** |
| M7 | Strategy | 能切换 function_calling / react / plan_execute | 看输出风格 |
| M8 | CLI | 一堆 alp 命令能用 | 手工跑 |
| M9 | Spec 模式 | 能生成三份 md | 手工验 |

**M6 是分水岭**——在它之前你有一堆零件，写完 M6 你就有一个跑得动的 Agent 了。

---

## 7. 进一步学习路线

读完这份文档，去干这些事：

1. **亲手跑起来**：按 [README.md](file:///c:/Users/25459/Desktop/测试/agent-project/README.md) 的指引 `pip install -e .` → 设 API Key → `alp doctor` → `alp run "读 README.md 告诉我这是啥项目"`。
2. **对照读源码**：本文档每一节都链接到对应源文件，打开代码看——这一步最重要。
3. **改一个工具**：加一个 `@tool("weather.query")` 调天气 API。
4. **换一个策略**：把 `loop.strategy` 改成 `react`，再跑同样的任务，对比输出风格。
5. **看 trace.jsonl**：打开 `~/.agentloop/logs/trace.jsonl`，看每一步发生了什么。
6. **读模块详文**：[`docs/modules/`](file:///c:/Users/25459/Desktop/测试/agent-project/docs/modules/README.md) 每个模块都有独立深度文档。

---

## 8. 一句话总结

> **一个 Agent = LLM + 工具 + 循环 + 安全 + 记忆 + 预算**。
> agentloop 把这 6 个东西分成模块化零件（M1-M9），通过一个状态机（THINKING→ACTING→OBSERVING）串起来，就是一个完整、可扩展、可观测的 Agent 框架。

**掌握了它，你就掌握了 90% 的 AI Agent 核心工程问题。**

祝玩得开心 🚀
