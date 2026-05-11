# 模块 06 · Tool System（工具注册与执行）

> 对应 tasks.md：M4
> 在系统中的位置：**Agent 的"手脚"** —— LLM 决定做什么，工具系统决定怎么做到

## 1. 这个模块是做什么的

把"Agent 能做的事"组织成一份**可声明、可扩展、可并发执行**的能力清单。分三层：

1. **Tool Registry**（声明层）：一个工具函数 → 一份 JSON Schema → 登记到全局表，同时"通知"LLM 可用。
2. **Tool Executor**（执行层）：接到 `tool_calls` → 参数校验 → 并发执行 → 收集结果/错误。
3. **Plugin Loader**（扩展层）：启动时扫描 `plugins/` 目录自动加载用户自定义工具。

## 2. 为什么需要它

### 2.1 为什么要"工具化"而不是硬编码

如果 Agent 每加一个能力就要改 Loop 代码，那 Agent 不可扩展。工具化的本质是把"能力"从代码结构里解耦出去：

- **能力是数据**：每个工具自带 schema，LLM 通过 schema 自主选择调用哪个。
- **新增能力零侵入**：丢一个 Python 文件到 `plugins/`，重启即可。
- **能力与模型无关**：换 provider 不影响工具库。
- **能力与策略解耦**：function_calling 和 react 策略调用的都是同一个工具集。

### 2.2 为什么需要 JSON Schema

LLM 看不到 Python 函数签名。它需要一份**结构化描述**来知道：

- 这个工具叫什么？
- 能干什么（description 是唯一说服 LLM 用它的东西）？
- 参数有哪些？类型？必填还是可选？
- 参数之间有没有约束？

Schema 是 Agent 与 LLM 之间的"契约语言"。LLM 基于这份契约生成 tool_calls，执行器反过来用它做入参校验——双向都靠 schema。

### 2.3 为什么需要独立的 Executor 层

工具函数本身是普通 Python 函数。如果 Loop 直接 `func(**args)` 调用：

- 无法统一超时；
- 无法并发；
- 无法捕获 / 分类异常；
- 无法做同文件写锁等协调；
- 无法拿到执行耗时、结果大小等观测数据。

Executor 承担所有这些**执行语义**，把工具函数本身保持简单。

## 3. 核心逻辑

### 3.1 注册时发生了什么

```
@tool(name="read_file", dangerous=False, side_effect=False)
async def read_file(path: str) -> str: ...
          │
          ├─ 读取函数签名 + docstring
          ├─ 用 Pydantic 自动生成 parameters schema
          ├─ 组装 ToolSpec(name, description, schema, handler, flags)
          └─ Registry.register(spec)
```

`dangerous` / `side_effect` 这类 flag **不是模型能看到的**，它们只给执行器和安全层用（比如决定是否触发审批、是否加写锁）。

### 3.2 Loop 拿到 tool_calls 后的执行流

```
Loop.observe_stage:
  for call in tool_calls:
    spec = Registry.get(call.name)       ← 找不到 → 回 error
    valid, args = spec.validate(call.arguments)
                                         ← schema 不过 → 回 {error: invalid_arguments, hint}
                                            这种错不计入"连续失败"（是 LLM 生成错了，不是工具问题）
    sanitized = sandbox.check(args)       ← 路径 / 命令等安全校验
    if spec.dangerous and not auto_approve:
        await approval.ask(call)
  results = await executor.run_parallel(specs_and_args)
```

### 3.3 Executor 的并发与协调

```
run_parallel(tasks):
  async with Semaphore(max_concurrency):
    for each task:
      lock = lock_registry.acquire(task.exclusive_key)   # 同文件写加锁
      try:
        result = await asyncio.wait_for(spec.handler(**args), timeout)
      except Timeout → ToolResult(error="timeout")
      except 可预期异常 → ToolResult(error=str(e))
      except 其它异常 → ToolResult(error=str(e), fatal=False) + 日志 warning
      finally: lock.release()
  return results  # 顺序对应入参顺序
```

**关键原则**：
- **永不抛出**给 Loop。所有异常都打包成 `ToolResult`，让 LLM 去解释。
- **超时视作错误**而非中止；Agent 可以根据错误信息决定重试或换路。
- **并发但有协调**：同一目标资源（同一文件路径）通过 lock 串行化。

### 3.4 Plugin Loader

```
启动时：
  for file in plugins/*.py:
    importlib.import_module(...)     ← 模块顶层的 @tool 装饰器自动执行，完成注册
```

用户只要写一个 .py 文件就能扩展能力；不需要改框架代码、不需要配置文件登记。

## 4. 内置工具设计原则

| 工具 | 必要性 | 设计要点 |
| --- | --- | --- |
| `read_file` | ★ | 必须在沙箱内；超大文件截断提示 |
| `write_file` | ★ | dangerous=true；先备份旧内容供回滚 |
| `edit_file` | ★ | find/replace 式；避免整文件覆盖导致的 prompt 浪费 |
| `list_dir` / `search_files` | ★ | 比 read 更便宜的"探索"手段，LLM 偏爱用 |
| `run_shell` | ★ | dangerous=true；跨平台抽象；黑名单过滤 |
| `http_fetch` | ☆ | 可 config 关闭（用于纯离线场景） |
| `ask_user` | ★ | 这是 HITL 的主要入口，不是普通工具 |
| `finish` | ★ | 显式终止工具，给策略提供"我做完了"的明确信号 |
| `spawn_subagent` | ☆ | 子 Agent 能力，见模块 07 |

**为什么需要 `finish` 工具**：
某些策略（如 plan_execute）需要明确的"停止信号"，而不是靠"assistant 消息没 tool_calls"来启发式判断。`finish(final_answer)` 让终止从隐式变显式。

**为什么需要 `ask_user` 工具**：
把"向用户求助"标准化成一次工具调用，使之可 trace、可计入迭代数、可被 HITL 层接管，而不是散落在 Loop 各处的特判。

## 5. 输入 / 输出 / 职责边界

| 管 | 不管 |
| --- | --- |
| 能力声明、参数校验、并发执行、超时、同资源协调 | 调用时机（Loop 决定）、审批决策（安全层）、沙箱（安全层） |

## 6. 与其他模块的关系

```
          ┌──── Registry ←── @tool / Plugin Loader
Loop ─────┤
          └──── Executor ──→ Sandbox / Approval（被调用做前置校验）
                        ──→ Store（写 tool_calls 表）
```

## 7. 关键设计决策

| 决策 | 为什么 |
| --- | --- |
| Schema 从函数签名自动生成，不手写 | 避免签名与 schema 漂移；改一处生效 |
| Async 统一 | 工具内部可能做 IO / HTTP / subprocess，同步会堵死 Loop；同步工具用 `run_in_executor` 包装 |
| 工具异常不抛出，打包成 ToolResult | 让 LLM 有机会自我纠错；Loop 逻辑更简单 |
| Schema 校验失败不计入失败计数 | 这是 LLM 的错，不是工具的错；应该鼓励 LLM 修正 |
| 同文件写互斥 | 并发修改同一文件的语义不明确；串行化避免未定义行为 |
| `dangerous` / `side_effect` flag 与 schema 分离 | 这些是执行器视角的元数据，不该暴露给 LLM |

## 8. 常见疑问

**Q: 为什么不把沙箱逻辑直接写在每个工具里？**
A: 违反 DRY，且容易漏。统一放安全层（模块 05）作为横切关注点。

**Q: LLM 会不会乱调工具？**
A: 会。缓解手段：(1) description 写清楚；(2) dangerous 工具必须走审批；(3) 失败通过 observation 回传给 LLM 自纠；(4) Loop 有最大迭代数兜底。

**Q: 工具返回超大内容怎么办？**
A: Executor 对 result 做大小检查，超阈值的落到文件，返回给 LLM 的是 `[truncated: path=... size=...]`。LLM 可以再发起一次 `read_file` 读取它需要的部分。

**Q: 如何接入 MCP 协议？**
A: 写一个 `MCPAdapter`，它在启动时连接 MCP server，把远端工具列表注册成本地 ToolSpec（handler 实际走 MCP 协议调用）。对 Loop 完全透明。
