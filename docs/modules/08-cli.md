# 模块 10 · CLI（命令行交互层）

> 对应 tasks.md：M8
> 在系统中的位置：**用户与系统之间的唯一人机接口**

## 1. 这个模块是做什么的

把系统能力映射成人类可用的命令与交互界面：

- `agent run "<task>"`：跑一个任务。
- `agent chat`：进入 REPL 交互。
- `agent resume <run_id>`：恢复暂停的 run。
- `agent trace <run_id>`：彩色回放一次 run 的全部状态转移。
- `agent runs list` / `agent cost report`：查看历史 / 成本。
- `agent spec init/run/review`：Spec 模式（模块 11）。
- `agent config edit/show`：配置。
- `agent tools list/describe`：查看可用工具。

除命令外，还承担**运行时 UI**：流式输出、工具调用面板、审批确认、HITL 输入、进度展示。

## 2. 为什么需要它

### 2.1 CLI 是本项目的产品形态

这个项目的交付物**就是一个命令行工具**。CLI 不是附属品，而是用户体验的主战场。如果 CLI 不好用，Agent 再强也用不起来。

### 2.2 为什么把"呈现"单独成模块

Agent 循环内部产生丰富的事件（THINK / ACT / OBSERVE / approval_needed / hitl_needed / compress_start / stream_delta …）。这些事件怎么"渲染"——文字颜色、面板结构、流式效果、是否折叠 tool 参数——都是**产品决策**，和"Agent 逻辑"完全是两码事。

把它们混在一起，Loop 会长出一堆 print 语句，难以测试、难以换前端（未来要做 Web UI 就得重写）。

### 2.3 用户需要"掌控感"

看不见 Agent 在做什么的用户是最不信任它的。CLI 必须做到：

- **看得见**：每次思考、每次工具调用都显示；
- **喊得停**：Ctrl+C 随时能打断；
- **问得动**：危险操作、HITL 时能清晰交互；
- **查得到**：事后能 trace、能看成本。

这些都是 CLI 层的责任。

## 3. 核心逻辑

### 3.1 命令分组

```
agent
├── run <task>           # 单次任务
├── chat                  # REPL
├── resume <run_id>       # 恢复
├── runs
│   ├── list              # 列出历史 run
│   ├── show <id>         # 详情
│   └── prune --older 30d # 清理老数据
├── trace <run_id>        # 彩色回放
├── tools
│   ├── list              # 可用工具
│   └── describe <name>   # 详情 + schema
├── config
│   ├── edit              # 调起编辑器
│   └── show              # mask 后打印
├── cost
│   └── report [--since]  # 成本统计
└── spec
    ├── init <feature>
    ├── run <feature>
    └── review <feature>
```

命令树用 Typer 的子命令机制组织，保持 `agent <group> <verb>` 的一致语法。

### 3.2 运行时渲染（最关键的部分）

Loop 发出的**事件流**需要被渲染成对用户友好的界面：

```
事件流                     CLI 渲染
───────────                ───────────────────────────────
state→THINKING             显示 "🧠 思考中..." spinner
stream_text_delta          实时累加渲染到"思考气泡"
stream_tool_call           切换展示为"🔧 调用工具：read_file"
state→AWAITING_APPROVAL    弹出审批面板（阻塞等待）
state→ACTING               工具执行中 spinner + 多工具并排
tool_started(name)         某工具行变"运行中"
tool_finished(name, res)   显示成功/失败标记 + 耗时
state→OBSERVING            折叠 tool 结果面板（可展开查看全文）
state→COMPRESSING          提示 "📦 压缩上下文..."
state→HITL                 弹出 HITL 提示框
state→DONE                 显示 final answer + 成本/迭代数汇总
state→FAILED               红色错误面板
```

用 Rich 的 `Live` + `Panel` + `Group` 组合：整个屏幕是一个实时刷新的布局，不同区域对应不同事件流。

### 3.3 REPL 的 slash 命令

`agent chat` 进入 REPL 后，除了正常对话，还支持一组 `/` 开头的控制命令：

```
/help       查看命令
/clear      清空当前会话
/exit       退出
/undo       撤销最后一次用户输入
/tools      列出可用工具
/model      切换模型（同 provider 内）
/strategy   切换策略
/cost       查看本会话成本
/resume N   恢复历史 run
```

为什么不用纯自然语言：这些是"操作 Agent 系统"的元命令，用自然语言容易与"给 Agent 的任务"混淆。斜杠命名空间隔离清晰。

### 3.4 Ctrl+C 的渐进式语义

一次 Ctrl+C：**请求暂停当前 run**（等当前调用自然结束 → PAUSED → 下次 resume）。
两次 Ctrl+C：**强制终止**（进程退出，PAUSED 可能不完整但 Store 能恢复到最后一次 checkpoint）。

这比"按一下就杀进程"更符合生产工具的直觉。

### 3.5 审批 / HITL 的 UI

不直接用 `input()`，而是：
- 冻结其他输出区（避免审批提示被后续日志冲走）；
- 展示结构化面板（包含上下文、意图、参数、预估影响）；
- 接受按键选择（y/n/e/a）；
- 选择后事件回灌给 Loop。

## 4. 输入 / 输出 / 职责边界

| 管 | 不管 |
| --- | --- |
| 命令解析、参数校验、事件订阅、屏幕布局、键盘输入 | 业务逻辑、Agent 行为、安全规则 |

## 5. 与其他模块的关系

```
用户 ──输入──→ CLI ──→ Runner.start/resume
                ↑   ←── 事件订阅 ── Loop（事件发布者）
                │   ←── 渲染数据 ── Store / Trace（查询类命令）
                │   ←── 决策请求 ── Approval / HITL
                ↓
              终端界面
```

CLI 是"事件消费者"，不主动查 Loop 内部状态；Loop 通过事件总线发布，CLI 订阅后渲染。这样 Loop 不需要知道"是 CLI 还是 Web UI 在看"。

## 6. 关键设计决策

| 决策 | 为什么 |
| --- | --- |
| 命令分组 `agent <group> <verb>` | 随功能增长保持发现性；比扁平命令更可扩展 |
| 事件总线 + 渲染层分离 | 未来做 Web UI 不改 Loop 代码 |
| Ctrl+C 两段语义 | 生产工具的标准期望，安全感强 |
| 流式 markdown 实时渲染 | 给用户"在说话"的感觉；冷启动后首 token 到屏幕时间是体验关键 |
| 工具结果默认折叠，可展开 | 避免大量工具输出淹没屏幕；需要时能看全 |
| 审批用按键而非文本输入 | 降低误操作，提高速度 |
| `agent trace` 用 trace JSONL 而非查 SQLite | 逐行回放匹配"时间线"心智模型；JSONL 天生适合 |

## 7. 常见疑问

**Q: Windows 中文编码会不会有问题？**
A: 启动时显式设置 `stdout.reconfigure(encoding="utf-8")`，并在 PowerShell 检测时输出 `chcp 65001`。实在有顽固终端，提供 `--no-unicode` fallback。

**Q: 彩色输出在不支持 ANSI 的终端会不会乱码？**
A: Rich 会自动检测终端能力，不支持时降级成纯文本。提供 `--no-color` 开关强制关闭。

**Q: 为什么不做 TUI（全屏界面）？**
A: CLI 的优势是可管道、可重定向、可嵌进脚本。全屏 TUI 会破坏这些特性。流式+分区的 Rich 渲染已能覆盖 95% 需求。

**Q: 长时间运行（比如 spec run）怎么避免"看起来卡住"？**
A: 每个状态转移都有事件，CLI 始终有 spinner + 最近动作提示；再配合 heartbeat（每 5 秒即使无事件也刷新一下状态描述）。
