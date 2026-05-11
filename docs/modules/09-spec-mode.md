# 模块 11 · Spec Development Mode（Spec 开发模式）

> 对应 tasks.md：M9
> 在系统中的位置：**Agent 的"工作方法论"封装**——让 Agent 按规范化流程开发软件

## 1. 这个模块是做什么的

把 "Requirements → Design → Tasks → Code" 这套**Spec 驱动开发方法论**作为一等公民集成到 Agent 里。用户通过三个命令完成规范化开发：

- `agent spec init <feature>`：生成三件套模板 → 人/Agent 填写。
- `agent spec review <feature>`：让 Agent 审查三件套一致性，输出审查报告。
- `agent spec run <feature>`：让 Agent 按 `tasks.md` 逐条执行并更新状态。

## 2. 为什么需要它

### 2.1 自由式 Agent 的痛点

直接 `agent run "实现一个登录模块"` 会发生什么：

- LLM 先调用 `list_dir` 乱翻一通，花 2 万 token 探索项目。
- 定下一个自己也说不清的实现方向，直接开写。
- 中途发现问题又回头，改了一堆文件。
- 跑完后用户看不懂"它到底改了什么、为什么这么改"。

**问题本质**：缺少显式的意图对齐 + 方案对齐 + 步骤对齐。

### 2.2 Spec 模式的价值

Spec 方法论强制 3 次对齐：

1. **需求对齐**（requirements.md）：做什么、不做什么、验收标准。
2. **方案对齐**（design.md）：技术选型、模块划分、接口、风险。
3. **步骤对齐**（tasks.md）：拆成可勾选的子任务，每步有明确交付。

有了这三份文件，Agent 的工作就从"自由发挥"变成"按图索骥"，**失控风险大幅下降**，**可复查性大幅上升**。

### 2.3 为什么把它做成独立模块而不是普通 prompt

如果只是"在 system prompt 里告诉 LLM 按 spec 跑"：
- Spec 文件靠 LLM 自己记住，长任务会忘；
- 任务状态（`- [ ]` → `- [x]`）靠 LLM 输出文本更新，不可靠；
- 不能可视化进度；
- 多轮交互中 spec 的权威性会被稀释。

Spec 模式把这些变成**框架级约束**：spec 文件是真相源，任务状态由框架维护，进度由 CLI 展示。Agent 只能"在 spec 给定的框里执行"。

## 3. 三件套的定位

| 文件 | 面向 | 作用 |
| --- | --- | --- |
| `requirements.md` | 用户 ↔ Agent | 对齐意图，防止方向走偏 |
| `design.md` | Agent ↔ Agent | 锁定技术方案，避免来回改设计 |
| `tasks.md` | 框架可解析 | 可执行、可追踪的 checklist |

三者是**递进关系**：上游决定下游的合法性。design 必须服从 requirements；tasks 必须覆盖 design 的全部模块。

## 4. 核心逻辑

### 4.1 `spec init <feature>`

```
mkdir docs/spec/<feature>/
  └─ 从 templates/ 拷贝三件套骨架
  └─ 打开编辑器让用户开始填（或交给 Agent 填初稿）
```

初始化后有两种模式：
- **Agent-assisted**：用户输入一句粗糙需求 → Agent 生成三件套初稿 → 用户审阅修改。
- **Manual**：用户自己写，Agent 只做 lint / review。

### 4.2 `spec review <feature>`

一次 Agent run，input 就是三份文件，task 是：

```
请审查 requirements/design/tasks 三文件是否一致：
1. design 是否覆盖 requirements 的所有 FR？
2. tasks 是否覆盖 design 的所有模块？
3. 是否存在互相矛盾 / 遗漏 / 模糊？
4. 验收标准是否可验证？

输出：Markdown 审查报告，含具体引用与修改建议。
```

这是 Agent 作为"审稿人"，不是"作者"。review 命令不改文件，只产出报告。

### 4.3 `spec run <feature>`

这是 Spec 模式最独特的部分，**框架接管了任务调度**：

```
解析 tasks.md
  → 抽出所有 `- [ ] TX.Y 任务描述` 项
  → 构建 TaskGraph（如有依赖关系）

for task in graph.topological_order():
  # 把三份 spec 作为 context 传给子 Agent
  subagent_run = Runner.start(
      task = task.description,
      context_files = [requirements, design, parent_tasks],
      strategy = "function_calling",
      budget = budget_per_task,
      parent_run_id = spec_run_id
  )

  result = await subagent_run.wait()

  if result.state == DONE:
    tasks_md.mark_complete(task.id)   # - [ ] → - [x]
    tasks_md.append_note(task.id, result.final_answer)
  elif result.state == FAILED:
    # HITL：让用户决定 skip / retry / abort
    decision = await hitl.ask(task, result.error)
    handle(decision)
  elif result.state == PAUSED:
    # 用户中断整个 spec run；可 resume
    store_spec_run_state()
    break
```

关键点：
- **每个任务是一个独立子 Agent run**：失败不影响其他任务、可单独 resume、可单独看 trace。
- **tasks.md 是权威状态源**：框架负责读写 `- [ ]`/`- [x]`，LLM 不直接操作它。
- **三件套始终作为 context**：Agent 随时能引用需求 / 设计，不会跑偏。

### 4.4 任务依赖与拓扑

`tasks.md` 用朴素约定表达依赖：

```markdown
## M3 · LLM Gateway
- [ ] T3.1 定义接口（依赖：T2.1）
- [ ] T3.2 实现 OpenAI Provider
```

Parser 识别"依赖：TX.Y"标签，构建 DAG。默认按文档顺序 + 里程碑分组 = 天然拓扑排序。

### 4.5 tasks.md 的状态维护

框架对文件的写操作是**结构化**的：
- 只改勾选框状态（`- [ ]` ↔ `- [~]` ↔ `- [x]`）。
- 在任务行下方追加 `  > 完成于 2026-05-01 14:22，run_id=abc123` 注释。
- 不改文本本身（用户仍是文件的"所有者"）。

用户可以随时手动编辑任务；下次 `spec run` 按新状态继续。

## 5. 输入 / 输出 / 职责边界

| 管 | 不管 |
| --- | --- |
| 三件套模板、文件解析、任务调度、状态维护 | Agent 怎么执行具体任务（交给 Loop） |

## 6. 与其他模块的关系

```
spec run <feature>
     ↓
Spec 模块（任务解析 + 调度）
     ↓
对每个任务 → Runner.start(子 Run) → Loop → …
     ↓
完成 → 更新 tasks.md
```

Spec 模块是 Runner 的**上层调度者**：它决定"跑哪些 run、按什么顺序"，具体每个 run 的执行仍走标准 Loop。

## 7. 关键设计决策

| 决策 | 为什么 |
| --- | --- |
| 三件套用 Markdown 而非 YAML/JSON | 人类优先可读；Agent 也最擅长处理 markdown |
| 每个任务独立子 run | 失败隔离、可单独 resume/trace；并行潜力（未来可并行无依赖任务） |
| 框架维护勾选状态而非 LLM 写 | 避免 LLM 漏改 / 乱改；保证状态可靠性 |
| 三件套作为"永久 context"，不参与压缩 | 它们是 Agent 的"宪法"，任何时候都不该被摘要掉 |
| review 只输出报告不改文件 | 修改权永远在用户手里；Agent 是参谋不是决策者 |
| init 提供 Agent-assisted 与 Manual 双模式 | 新手用 Agent 起草降低门槛，熟手自己写更准确 |

## 8. 与本项目自身的"吃自己狗粮"

讽刺地说：本项目的 `docs/spec/` 下的三份文件本身，就是用这套方法论产出的（只不过目前是人和模型协作写的）。

未来这个 Agent 跑起来后，可以用它自己来开发自己的新功能：
```
agent spec init add-mcp-support
agent spec run add-mcp-support
```

这也是检验这个模块是否真的好用的最硬核测试。

## 9. 常见疑问

**Q: 并行执行多个任务安全吗？**
A: 初版**不并行**，按拓扑顺序串行。多任务并行会带来文件冲突、context 竞争等新问题，后续优化再说。

**Q: 如果 tasks.md 被用户改得和 design 不一致了怎么办？**
A: `spec run` 前可强制走一次隐式 review；严重不一致会提示用户 `spec review` 后再 run。

**Q: 每个任务是单独 run，会不会每次都要重新"探索项目"？**
A: 会一定程度浪费 token。缓解手段：design.md 里列出"关键文件清单"作为 context，子 run 直接读；也可让子 run 共享一份"项目快照"（future 优化）。

**Q: 可以只用某部分吗？（比如只想 review 不想 run）**
A: 完全可以。三个命令互相独立；用户可以只写 requirements 让 Agent 填 design，也可以手写全部只用 review。
