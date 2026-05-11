# 模块 09 · Execution Strategies（执行策略）

> 对应 tasks.md：M7
> 在系统中的位置：**插入 Loop 的"大脑风格"**，决定 Agent 怎么思考

## 1. 这个模块是做什么的

提供三种可插拔的"执行风格"，每种风格描述了 **Agent 与 LLM 交互的约定**：

- `function_calling`：用 LLM 原生的工具调用协议（默认）
- `react`：用文本格式 Thought/Action/Observation（兼容不支持原生工具的模型）
- `plan_execute`：先做计划，再逐步执行（适合长任务）

Loop 的状态机不变，策略只决定三件事：

1. **怎么写 system prompt**（告诉 LLM 本次对话的规则）；
2. **怎么解析 LLM 响应**（从响应里抽出"下一步动作"）；
3. **怎么判断终止**（什么样的响应算"做完了"）。

## 2. 为什么需要它

### 2.1 模型能力参差不齐

- GPT-4o / Claude 3.5 / DeepSeek-V3 原生支持 tool_calls → 用 function_calling 最稳。
- 小模型 / 开源微调模型可能不支持，只能用文本提示（ReAct 风格）。
- 超长任务交给原生 tool calling 容易偏离路径，明确的 Plan 作为"锚"更稳。

同一套 Agent 必须能跑在这些不同能力的模型上，策略层就是这个抽象。

### 2.2 任务类型不同

- **探索型任务**（"帮我看看这个项目"）：function_calling，动态好。
- **确定性流程**（"把每个文件转一遍格式"）：plan_execute，明确的 checklist 更稳。
- **弱模型**：react 对 prompt 敏感但格式简单。

让用户能**声明式**选择策略，而不是被框架锁死。

### 2.3 不是所有交互都叫"function calling"

哪怕都用原生协议，不同 provider 也有差异（见模块 05）。策略层让 Loop 和"协议细节"彻底解耦：Loop 拿到的永远是抽象的"next action"——是 tool call 还是 final answer。

## 3. 三种策略的核心差异

### 3.1 function_calling（默认）

**怎么写 prompt**：
```
system: "你是一个 Agent，可用工具如下。根据用户任务，
         调用工具完成任务；完成时调用 finish 工具或直接回复。"
tools: [自动从 Registry 序列化]
```

**怎么解析响应**：直接用 Gateway 归一化后的 `assistant.tool_calls`。

**怎么判断终止**：
- 响应无 tool_calls → DONE；
- 或调用 `finish(final_answer)` 工具 → DONE。

**适用**：GPT-4o、Claude 3.5 Sonnet、DeepSeek、Qwen2.5 Max 等支持原生工具的模型。

---

### 3.2 react

**怎么写 prompt**：
```
system: "... 按照以下格式回复：
Thought: <你的思考>
Action: <工具名>
Action Input: <JSON 参数>

或者当任务完成：
Thought: <总结>
Final Answer: <答案>
..."
tools: 不通过 API 传，而是在 prompt 里以文本列出
```

**怎么解析响应**：用正则 / 结构化 parser 提取 Thought / Action / Action Input 三段，映射成内部 `ToolCall`。

**怎么判断终止**：响应中出现 `Final Answer:` 标记。

**格式错误怎么办**：
- 如果 parser 失败，注入一条 reminder："请严格按格式回复，你的上一条回复无法解析"，再试一次；
- 连续失败 2 次 → FAILED。

**适用**：没有原生 tool_calls 的模型（开源小模型、某些老版本），以及需要"思考透明"的场景。

---

### 3.3 plan_execute

**两阶段**：

**阶段 1 - 规划**：
```
system: "用户任务如下。请先输出执行计划，JSON 格式：
{plan: [
   {id: 1, goal: '...', tool_hint: 'read_file'},
   {id: 2, goal: '...', ...}
]}
不要开始执行，只输出 plan。"
```
Loop 解析出 plan，存入 `RunContext.meta.plan`。

**阶段 2 - 执行**：
```
for step in plan:
  system: "当前执行第 {step.id} 步: {step.goal}"
  进入 function_calling 式循环，但限制在该 step 的范围内
  step 完成 → 标记 step 状态 → 下一个
```

**终止**：所有 step 完成，或某步失败升级 HITL 由用户决定 skip/abort。

**为什么需要它**：
- 长任务里 Agent 容易"忘了初衷"，plan 是显式的锚；
- 可以让用户在执行前**审阅 plan**，早期介入成本低；
- plan 完成进度可视化（CLI 里打进度条），用户体验好。

**适用**：确定性流程、spec run 命令（按 tasks.md 跑任务）、批量处理。

## 4. 策略与 Loop 的接口

策略通过统一接口注入 Loop：

```
StrategyInterface:
  build_system_prompt(task, tools) → str
  serialize_tools(tools)            → 传给 Gateway 的 tools 参数（可能是空）
  parse_response(assistant_msg)     → List[ToolCall] | FinalAnswer | ParseError
  is_terminal(response)             → bool
  on_step_complete(ctx, step)       → None  # plan_execute 在每个 step 完成时用
```

Loop 永远对 `StrategyInterface` 编程，不 care 具体是哪种策略。

## 5. 职责边界

| 管 | 不管 |
| --- | --- |
| prompt 模板、响应解析、终止判断 | 工具执行、LLM 调用、状态机本身 |

## 6. 与其他模块的关系

```
Loop ──询问策略──→ Strategy（当前策略实例）
                    ├─ prompt_builder
                    ├─ parser
                    └─ terminator

Config ──选择策略──→ strategy_registry.get(name)
```

策略与 Provider **正交**：react + Claude 组合可以，function_calling + DeepSeek 也可以。

## 7. 关键设计决策

| 决策 | 为什么 |
| --- | --- |
| 提供三种策略而不只做 function_calling | 覆盖小模型 / 长任务场景，拒绝"只支持主流模型"的窄定位 |
| 策略层只负责 prompt/parser/terminator | 保持 Loop 的状态机不被策略污染，换策略零改动 Loop |
| plan_execute 的 plan 持久化到 RunContext.meta | 可 resume；可 CLI 可视化；LLM 中途"忘记"时能再次提示 |
| react 的格式错误会注入 reminder 重试一次 | 容忍小模型偶发格式漂移，但不无限迁就 |
| 策略注册用 registry 模式 | 未来新增策略（如 Reflexion / Tree-of-Thought）零侵入 |

## 8. 常见疑问

**Q: 默认策略怎么选？**
A: `function_calling`。它在主流模型上最稳定、token 消耗最少（工具定义由 provider 压缩）、Loop 集成最简单。

**Q: 一次 run 能不能中途换策略？**
A: 不能。策略决定了 prompt / 消息结构，中途换会让历史消息与 system prompt 不匹配。确实需要时用"子 Agent"。

**Q: 新加策略要改 Loop 吗？**
A: 不需要，只要实现 `StrategyInterface` 并注册即可。这是策略层抽象的核心价值。

**Q: plan_execute 的 plan 会被 LLM 自己修改吗？**
A: 允许，在设计上每步结束后 LLM 可以回报"建议新增/跳过某步"，由 Loop 更新 plan。这是处理"规划时未知、执行时才知道"的常见情况的需要。初版可先做只读 plan，后续迭代放开。
