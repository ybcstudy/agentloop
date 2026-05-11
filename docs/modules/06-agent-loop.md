# 模块 08 · Agent Execution Loop（执行循环）★ 核心

> 对应 tasks.md：M6
> 在系统中的位置：**整个系统的心脏**，把所有其他模块编排起来完成一次任务

## 0. 为什么这是整个项目的核心

Agent 的"智能"并不来自 LLM，而来自**循环**。LLM 只是"一次推理"；是循环决定了：

- 下一步做什么（取决于前一步结果）；
- 出错了怎么办（重试 / 换路 / 求助）；
- 什么时候停（完成 / 超预算 / 被中断）；
- 怎么记住做过什么（上下文管理）。

循环的质量直接决定 Agent 的**可用性**。把循环当作"一个 while + 一次 chat + 一次 tool call"的思路是玩具级的；生产可用的循环需要是一个**显式状态机** + **稳健的错误处理** + **可观测可恢复**的系统。这个模块就是这件事。

## 1. 这个模块是做什么的

运行一个**显式的状态机**，推动 `RunContext` 从 `IDLE` 走到 `DONE / FAILED / PAUSED`。每一步：

1. 决定下一动作（思考 / 执行 / 观察 / 压缩 / 求助 / 终止）；
2. 调用相应子模块（LLM Gateway / Tool Executor / Approval / HITL / Context Manager）；
3. 更新 Context 并 checkpoint 到 Store；
4. 写 Trace。

## 2. 为什么设计成状态机而不是简单 while 循环

对比两种写法：

**朴素 while**：
```python
while True:
    resp = llm(msgs, tools)
    if not resp.tool_calls: break
    for c in resp.tool_calls:
        msgs.append(tool(c))
```
问题：审批怎么插？中断怎么保存？连续失败怎么识别？上下文爆炸怎么办？HITL 怎么接？→ 堆进 while 后变成面条代码。

**状态机**：
```
每次进入一个状态，只处理该状态的职责，然后决定"下一步去哪个状态"
```
优点：
- 每种异常情况（审批、HITL、压缩、中断）都是一个**独立状态**，逻辑不交叉；
- 状态转移全部显式，可 trace、可 resume；
- 新增能力 = 新增一个状态 + 加几条转移边，不动其他逻辑。

这是把"Agent"从脚本级工具提升到系统级工具的关键抽象。

## 3. 状态机全景

```
        ┌───┐ start(task)
        │IDLE│────────────┐
        └────┘             ▼
                        ┌──────────┐
             ┌─────────▶│ THINKING │──────── final_answer ──▶ DONE
             │          └──────────┘
             │   has tool_calls │        ctx 超阈值
             │   & dangerous     │            │
             │          ▼        │            ▼
             │   ┌─────────────┐│     ┌─────────────┐
             │   │ AWAITING    ││     │ COMPRESSING │
             │   │ APPROVAL    ││     └──────┬──────┘
             │   └──────┬──────┘│            │
             │    approve│      │ auto       │
             │          ▼       ▼            │
             │   ┌─────────────────┐          │
             │   │     ACTING       │          │
             │   │ （并发执行工具）  │          │
             │   └─────────┬───────┘          │
             │             ▼                  │
             │    ┌─────────────┐              │
             │    │ OBSERVING   │──────────────┘
             │    └──────┬──────┘
             │           │ 连续失败过多
             │           ▼
             │    ┌──────────┐ user input
             └────│   HITL   │◀──────────
                  └──────────┘
        任何状态 + SIGINT → PAUSED
        PAUSED + resume  → 恢复到 PAUSED 之前那个状态继续
        超预算 / 致命错误 → FAILED
```

## 4. 各状态的职责与为什么存在

### 4.1 `THINKING` —— 向 LLM 请求下一步
- **职责**：组装 messages → 调 Gateway → 聚合流式响应为一条 assistant Message → 解析是否有 tool_calls / 是否 final。
- **为什么独立**：LLM 调用是最慢、最贵的一步；单独成态才能做好流式展示、可打断、可重试。

### 4.2 `AWAITING_APPROVAL` —— 等用户确认
- **职责**：对 dangerous 工具调用逐个问用户 → 记录决策 → 把决策（approve / deny / edit）灌回 tool_call。
- **为什么独立**：审批需要**阻塞**，也可能**长时间等待**；如果和 THINKING 混在一起，流式渲染逻辑会崩。

### 4.3 `ACTING` —— 并发执行工具
- **职责**：把通过审批的 tool_calls 交给 Executor 并行执行，收集 results。
- **为什么独立**：并发、超时、资源协调是一整套执行语义；和"思考"完全不同的世界。

### 4.4 `OBSERVING` —— 把工具结果回填
- **职责**：每个 tool_call 对应追加一条 role=tool 消息；更新失败计数；决定是回 THINKING 还是升级 HITL / COMPRESSING。
- **为什么独立**：回填不是无脑 append，要判断结果大小（超大截断落盘）、判断错误类型（升级策略）、判断是否需要压缩。

### 4.5 `COMPRESSING` —— 上下文压缩
- **职责**：发现 token 占用超过窗口 75% → 保留 system + 最近 K 轮原文 → 用 LLM 把中间历史压缩成摘要消息 → 替换。
- **为什么独立**：压缩本身是一次独立的 LLM 调用，不能和主任务调用混在一起；压缩过程也应该可 trace。

### 4.6 `HITL` —— 人工介入
- **职责**：工具连续失败 / 被拒 / LLM 主动调用 `ask_user` → 打开提示等用户输入 → 用户回复作为 user 消息追加。
- **为什么独立**：HITL 是系统设计的**一等公民**，不是"异常分支"。真实世界的复杂任务一定需要人来定夺，硬把它藏起来是自欺欺人。

### 4.7 `PAUSED` —— 可恢复的暂停
- **职责**：捕获 SIGINT → 等当前正在进行的 LLM/tool 调用自然结束 → 把"原本要去的下一个状态"连同 pending_tool_calls 一起存盘。
- **为什么独立**：不暂停就没恢复；不 checkpoint 就不可能恢复到确定的点。把 PAUSED 做成一等状态是可恢复性的基础。

### 4.8 `DONE` / `FAILED` —— 终态
- **职责**：写最终答案或错误、累计成本、关闭资源。
- **为什么独立**：终态必须被 Runner 识别，才能做收尾（Store 更新、CLI 显示）。

## 5. 关键设计逻辑

### 5.1 终止条件（四选一）

```
1. LLM 返回无 tool_calls 的 assistant 消息  → 自然终止 → DONE
2. LLM 调用 finish(answer) 工具            → 显式终止 → DONE
3. 超预算（iter / tokens / usd / wall）    → FAILED
4. 用户 Ctrl+C                             → PAUSED（保留断点）
```

**为什么需要"显式 finish 工具"**：
部分策略（如 plan_execute）或小模型经常"话唠"，哪怕 plan 跑完了还要再补几句总结，导致循环停不下来。提供 `finish(answer)` 让终止信号从启发式变成确定性。

### 5.2 错误的四层分类

```
① 参数错误（schema 不通过）
   → 回 observation: {error: "invalid_arguments", hint}
   → 不计入连续失败（这是 LLM 的问题，应鼓励纠正）

② 运行时错误（文件不存在等）
   → 回 observation: {error: msg}
   → 失败计数 +1，连续达到阈值升级 HITL

③ 超时
   → 回 observation: {error: "timeout"}
   → 失败计数 +1

④ 致命错误（沙箱拒绝、预算告罄）
   → 立刻终止或升级 HITL，不给 LLM 继续尝试的机会
```

**为什么分四层**：一刀切"所有错误都回给 LLM"会让 Agent 在沙箱边界反复撞墙；一刀切"任何错都停"又会让小问题中断任务。必须按错误性质分层处理。

### 5.3 并发 vs 串行的决策

LLM 一轮返回多个 tool_calls 时：

- **默认并发**：用户希望快。
- **但同资源串行**：同一文件的两次 write 必须排队。
- **副作用链串行**：若 tool A 的 result 是 tool B 的 arg，LLM 就不会把它们放在同一轮（因为它还没看到 A 的结果）；所以同一轮返回多个时，天然意味着"无依赖，可并发"。

这个假设在 99% 情况下成立；例外由 Executor 的资源锁兜底。

### 5.4 上下文压缩的时机

**太早**：压缩后丢失细节，LLM 忘了关键信息。
**太晚**：上下文溢出，一整次 chat 直接 400。

选择触发点 = **模型窗口的 75%**。原因：
- 给下一轮 response 留 25% 余量；
- 75% 时历史已足够丰富，摘要能抓住主线；
- 可配置，便于不同模型调。

保留策略 = **system + 最近 K 轮原文**：
- system 必须留，它定义了 Agent 身份；
- 最近 K 轮（默认 8）是正在推进的"工作记忆"，不能摘要；
- 更早的内容用 LLM 生成 `[past actions + key findings + produced artifacts]` 三段式摘要。

### 5.5 失败升级 HITL 的阈值

```
连续同名工具失败 ≥ cfg.max_tool_retries（默认 3）
  → 进入 HITL
  → 展示失败序列，请用户选 retry / skip / edit / abort
```

为什么按"同名工具"而不是"全局失败"：
- 一次 run 里不同工具的失败可能毫不相关；
- 同一工具连续失败通常意味着"方法不对"，此时 LLM 自己换路的概率低，该叫醒人了。

### 5.6 中断与恢复的原子性

SIGINT 不是立即停止。流程是：

```
SIGINT 到达
  ↓
设置 cancel_flag = True（不打断正在进行的调用）
  ↓
当前状态自然结束（一次 chat 或一次 tool batch 完成）
  ↓
在下一次 _transition 前看到 flag = True → 进入 PAUSED
  ↓
pending_tool_calls + 下一个本应进入的状态 一起落盘
  ↓
进程退出
```

为什么要等当前调用结束：
- 工具调用中途 kill 会留下半改的文件（写到一半）；
- LLM 调用中途 kill 浪费已消耗的 token；
- 等它自然结束能拿到确定的结果，恢复点是干净的。

resume 时：
```
从 Store 读 RunContext → 看最后一次 step 里记录的 "next_state"
  ├─ ACTING：pending_tool_calls 尚未执行 → 直接跳到 ACTING
  ├─ OBSERVING：tool_calls 执行完但未回填 → 跳到 OBSERVING
  └─ THINKING：干净点 → 正常 THINKING
```

## 6. Loop 与其他模块的交互图

```
                        ┌──────────────┐
                        │   Runner     │ start / resume / 收尾
                        └──────┬───────┘
                               │
                        ┌──────▼───────┐
                ┌──────▶│  Agent Loop  │──────▶ Strategy（决定 prompt 与 parser）
                │       └──┬────┬──┬──┘
                │          │    │  │
          每步checkpoint   │    │  │
                │     LLM │ Tool│  │ Context
                │         │     │  │ Manager
                │         ▼     ▼  ▼
     ┌──────────┐   Gateway  Executor  Compressor
     │  Store   │   │         │
     └──────────┘   │         ▼
                    │     Security(Sandbox + Approval)
                    │
                    └───→ Trace（只写）
```

Loop 是**中心协调者**，但它不实现任何"能力"，只负责"编排"。所有脏活都委托给其他模块。

## 7. 职责边界

| 管 | 不管 |
| --- | --- |
| 状态机、转移逻辑、迭代/预算控制、错误分层、checkpoint、HITL/审批的编排 | LLM 协议、工具实现、沙箱规则、审批 UI（全是下游模块的事） |

## 8. 关键设计决策（汇总）

| 决策 | 为什么 |
| --- | --- |
| 显式状态机 | 可观测、可恢复、可扩展；比面条 while 更可控 |
| 每步都 checkpoint | 崩溃也能 resume；调试时能看完整现场 |
| 工具错误回 LLM 而非抛出 | 让 Agent 有自愈能力 |
| 连续失败升级 HITL | 避免死循环；尊重"该问人的时候就问人" |
| 上下文压缩由 Loop 触发，不由 Provider 触发 | 压缩是 Agent 级决策，不是 LLM 级 |
| 中断等当前调用自然结束再 PAUSE | 恢复点必须是确定性的 |
| Runner 与 Loop 分离 | Loop 保持纯函数风格，便于测试 |
| 不在 Loop 内直接判断"危险" | dangerous 判断在安全层；Loop 只根据审批结果分发 |

## 9. 可演进方向（留的口子）

- **Agent 图（多 Agent）**：现有状态机是单线；未来可把 `spawn_subagent` 产生的子 Run 扩展成真正的并行图执行。
- **回放 debug**：利用 Store + Trace，未来可做"基于历史 run，重新选择某步换个决策"的交互式回放。
- **成本预测**：根据 task 的 tokens / 历史平均迭代数预估总成本，在 Runner 阶段提前告警。
- **Speculative Execution**：对读类工具投机先跑，LLM 真发起时直接命中缓存（进阶优化，非必需）。

## 10. 常见疑问

**Q: 为什么不用 LangGraph 等现成的图执行框架？**
A: LangGraph 是好选择，但它的抽象假设你把每个状态都写成图节点——学习曲线和版本绑定代价不低。一个用 asyncio + enum 就能写清楚的状态机，没必要上重型框架。未来扩展到复杂多 Agent 图时再考虑。

**Q: 状态这么多，会不会转移边定义不完导致 bug？**
A: 所有合法转移在 `_transition(ctx, new_state)` 里集中校验（非法转移直接 assert）。单测重点就是"给定旧状态 + 事件 → 断言新状态"。

**Q: Loop 单步开销有多大？**
A: 除了 LLM 和工具本身的耗时，Loop 自身的状态转移、落库、trace 写入通常在 10-30ms。SQLite 用 WAL 模式下写入基本无阻塞。
