# 模块逻辑文档总览

> 对应 tasks.md 的里程碑 M0 ~ M9
> 每份文档只谈**逻辑与设计动机**，不涉及代码细节
> 顶层方案文档请见 [../spec/](../spec/)

## 阅读顺序建议

按**依赖方向**自下而上读，核心是模块 08（执行循环）。

| # | 文档 | 对应里程碑 | 在系统中的角色 | 核心价值 |
| --- | --- | --- | --- | --- |
| 01 | [Runner + Config + Logging](./01-runner-config.md) | M0 · M1 | 最外层调度 + 配置 + 可观测 | 让 Loop 保持纯函数风格 |
| 02 | [State & Store](./02-state-store.md) | M2 | 数据模型 + SQLite + Trace | 恢复 / 回放 / 真相源 |
| 03 | [LLM Gateway](./03-llm-gateway.md) | M3 | 远程大模型统一入口 | 换模型 = 改配置 |
| 04 | [Tool System](./04-tool-system.md) | M4 | Agent 的手脚 | 能力声明 + 并发执行 |
| 05 | [Security Layer](./05-security.md) | M5 | 工具执行守门人 | LLM 出错也不毁盘 |
| 06 | [Agent Loop](./06-agent-loop.md) ★ | M6 | 系统心脏 | 显式状态机 + 可恢复 |
| 07 | [Execution Strategies](./07-strategies.md) | M7 | Agent 的思考风格 | function_calling / react / plan_execute |
| 08 | [CLI](./08-cli.md) | M8 | 人机界面 | 用户掌控感 |
| 09 | [Spec Mode](./09-spec-mode.md) | M9 | 方法论封装 | 规范化开发 |

## 一张图看全局

```mermaid
graph TB
    User[用户] -->|命令| CLI
    CLI -->|启动| Runner
    Runner -->|组装 RunContext| Loop

    Loop -->|chat| Gateway[LLM Gateway]
    Loop -->|exec| ToolExec[Tool Executor]
    Loop -->|prompt/parse| Strategy
    Loop -->|checkpoint| Store

    Gateway --> OpenAI & Claude & Compat
    ToolExec --> Registry
    ToolExec -->|前置校验| Security
    Registry --> Builtin & Plugins

    Store --> SQLite[(SQLite)]
    Store --> Trace[JSONL]

    Spec[Spec Mode] -->|每任务| Runner
    Runner -->|事件总线| CLI
```

## 模块间核心协议

| 协议 | 双方 | 内容 |
| --- | --- | --- |
| RunContext | Runner ↔ Loop | 一次 run 的完整状态 |
| LLMChunk 事件流 | Gateway → Loop | text/tool_call/usage 归一化事件 |
| ToolCall + ToolResult | Loop ↔ Executor | 工具调用的入参与结果封装 |
| AgentState 事件 | Loop → CLI | 状态转移广播 |
| ApprovalDecision | Security → Loop | 审批结果回流 |
| StrategyInterface | Loop → Strategy | build_prompt / parse / is_terminal |

## 贯穿全系统的几个设计原则

1. **状态是真相源**：内存可丢，Store 不能丢；每步 checkpoint。
2. **Loop 保持纯**：外部副作用（信号、IO、UI）推到边界模块。
3. **出错不抛，让 LLM 自愈**：工具错误封装成 observation，不中断循环。
4. **能力用数据声明**：工具、策略都用注册表，扩展零侵入。
5. **换 provider = 改配置**：模型差异全部堵在 Gateway 层。
6. **人是一等公民**：审批 / HITL 是显式状态，不是异常分支。
7. **可观测优先**：没 trace 的 Agent 是盲盒，每步必须可回放。

## 里程碑到模块的映射

| tasks.md 里程碑 | 对应模块文档 |
| --- | --- |
| M0 项目骨架 | 01 |
| M1 配置与基础设施 | 01 |
| M2 数据模型与状态存储 | 02 |
| M3 LLM Gateway | 03 |
| M4 工具系统 | 04 |
| M5 安全层 | 05 |
| **M6 Agent 执行循环** | **06 ★** |
| M7 执行策略 | 07 |
| M8 CLI 交互 | 08 |
| M9 Spec 开发模式 | 09 |
| M10 打包 & 验收 | 无独立模块，跨全系统 |

## 如果只读三份

如果时间有限，按这个顺序读三份最能抓住系统骨架：

1. **[06 Agent Loop](./06-agent-loop.md)** —— 理解系统的心脏
2. **[02 State & Store](./02-state-store.md)** —— 理解"可恢复"的基础
3. **[04 Tool System](./04-tool-system.md)** + **[05 Security](./05-security.md)** —— 理解"能力 + 约束"的对称设计
