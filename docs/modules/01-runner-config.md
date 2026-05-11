# 模块 01 · Runner（项目骨架 & 运行管理器）

> 对应 tasks.md：M0 · M2 的部分
> 在系统中的位置：**最外层调度者**，CLI 之下，Agent Loop 之上

## 1. 这个模块是做什么的

Runner 是一次 **"任务执行"（Run）的总调度者**。用户从 CLI 发起一个任务，Runner 负责：

1. 生成唯一 `run_id`，把任务登记到状态存储。
2. 组装 `RunContext`（策略、预算、初始 messages、工具白名单等）。
3. 把 Context 交给 **Agent Loop** 去跑。
4. 在循环结束（完成 / 失败 / 暂停）后做收尾：写入最终状态、汇总 token 用量与成本、输出结果给 CLI。
5. 捕获 `SIGINT`、`resume` 等外部事件，负责把它们翻译成 Loop 能理解的"状态转移意图"。

## 2. 为什么需要它

一定要把"**调度**"和"**循环**"分开：

- **Agent Loop 是纯内部状态机**，它关心 THINK/ACT/OBSERVE。
- **Runner 是外部世界的代理**：处理信号、超时、进程级别的资源管理、资源回收。

如果把这些放进 Loop，Loop 就会既要处理自身状态，又要处理操作系统/CLI 的事件，职责爆炸。Runner 的存在让 Loop 保持"输入 Context → 输出 Context"的纯函数风格（便于测试、便于 replay）。

## 3. 核心逻辑

```
CLI → Runner.start(task, options)
         │
         ├─ 生成 run_id
         ├─ 组 RunContext（读配置、挑 provider、准备 tools 白名单）
         ├─ Store.create_run()          ← 落库
         ├─ signal.install(SIGINT)      ← 注册中断钩子
         ├─ await AgentLoop.run(ctx)    ← 交给循环
         │       ↑
         │       状态持续通过 Store 落盘
         │
         └─ 收尾：
              - 成功：写 final_answer + cost
              - 失败：写 error + state=FAILED
              - 暂停：写 state=PAUSED + pending_tool_calls
```

`resume` 分支：
```
CLI → Runner.resume(run_id)
         ├─ Store.load_run(run_id) → RunContext
         ├─ 断言 state ∈ {PAUSED, FAILED}
         ├─ await AgentLoop.run(ctx)
```

## 4. 输入 / 输出 / 职责边界

| 项 | 内容 |
| --- | --- |
| 输入 | 用户任务字符串 + 运行选项（strategy、budget、provider 覆盖） |
| 输出 | Run 最终状态、最终答案、成本汇总 |
| **管** | run 生命周期、信号、配置绑定、Store 入口 |
| **不管** | 怎么 THINK / 怎么调工具 / 怎么调 LLM（都在 Loop 里） |

## 5. 与其他模块的关系

- **上游**：CLI（把用户意图翻译成调用）。
- **下游**：Agent Loop（执行）、State Store（落盘）、Config（读取）。
- **横向**：与 LLM Gateway / Tool Registry **不直接交互**——它只通过 Context 间接传递。

## 6. 关键设计决策与为什么

| 决策 | 动机 |
| --- | --- |
| 每次 run 一个全新 `run_id`（UUID） | 便于 trace 回放、跨会话引用、父子 Agent 关联 |
| Runner 无状态，所有状态写 Store | 进程崩溃也能 resume，永远以 Store 为真相源 |
| 信号处理放在 Runner，不在 Loop | 信号是进程级副作用，Loop 要保持纯 |
| Runner 只组装 Context，不解释 Context | 让执行策略与配置解耦，未来加新字段不影响 Runner |

---

# 模块 02 · Config（配置体系）

> 对应 tasks.md：M1

## 1. 这个模块是做什么的

加载、校验、合并配置，供全系统使用。配置来源优先级：

```
命令行参数  >  环境变量  >  用户配置 ~/.local-agent/config.yaml  >  内置默认值
```

## 2. 为什么需要它

- **多 provider** 的 API Key / base_url 不适合硬编码。
- **策略 / 预算 / 安全阈值** 不同用户差异大，必须外置。
- **敏感字段**（API Key）需要从环境变量读取，不能落日志。
- **类型与结构保证**：配置错误应在启动时立刻报错，而不是跑到半截崩。

## 3. 核心逻辑

1. 用 Pydantic 定义结构（`ProviderConfig` / `AgentConfig` / `BudgetConfig` / `SecurityConfig`）。
2. 启动时：读默认 → 合并用户 yaml → 环境变量占位 `${ENV}` 替换 → Pydantic 校验。
3. 生成一个全局 **只读** `Settings` 对象注入到其他模块。
4. `agent config edit` 打开文件，`agent config show` 打印（API Key 自动 mask）。

## 4. 职责边界

| 管 | 不管 |
| --- | --- |
| 结构、校验、来源合并、敏感字段遮蔽 | 配置的业务使用（交给具体模块） |

## 5. 与其他模块的关系

被所有模块读取，但**没有人写它**（运行中不可变）。这是为了让一次 Run 的行为完全由初始配置决定，便于复现。

## 6. 关键决策

- **Pydantic v2**：零成本得到类型/约束/错误信息。
- **占位符替换而不是加密**：工具级简单，安全依赖 OS 的权限保护。
- **启动即失败**（fail fast）：避免跑一半才发现 provider 没 key。

---

# 模块 03 · Logging & Trace（日志与追踪）

> 对应 tasks.md：M1 · M2 的 trace 部分
> 注：代码实现在 `memory/trace.py`，但逻辑上属于"可观测"能力，这里单独说明

## 1. 这个模块是做什么的

两条管道：

- **普通日志**：面向开发者 / 调试，按 level 过滤，人读。
- **Trace**：面向 Agent 行为回放，每一步状态转移一条 JSONL，机读。

## 2. 为什么需要它

Agent 的行为**非确定性**（同一 prompt 下次输出可能不同）。想要"事后复盘"必须把：

- 每次 LLM 请求的 messages / tools / response
- 每次工具调用的 args / result / duration
- 每次状态转移

**完整、结构化、按时间顺序**地落下。没有这个，调试 Agent 等于盲猜。

## 3. 核心逻辑

- 所有 `_transition(ctx, new_state)` 都会同步写一行 trace。
- LLM Gateway 在 chat 前后各写一行（request / response）。
- Tool Executor 在每次工具调用前后各写一行。
- trace 文件按 run_id 分片：`~/.local-agent/traces/{run_id}.jsonl`。
- `agent trace <run_id>` 命令重新解析 JSONL，用 Rich 彩色渲染成时间线。

## 4. 职责边界

| 管 | 不管 |
| --- | --- |
| 日志格式、落盘、回放渲染 | 数据是否正确（由调用方保证）、日志策略（由 config 管） |

## 5. 关键决策

- **JSONL 而非 JSON 数组**：流式写入，进程崩溃不破坏文件。
- **trace 不承担"状态恢复"职责**：resume 只读 SQLite，不读 trace。trace 是只增档案，SQLite 是真相源。
- **API Key 永不进 trace**：在序列化层 mask。
