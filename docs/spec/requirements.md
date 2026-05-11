# 本地 Agent 系统 - 需求文档（Requirements）

## 1. 项目概述

### 1.1 背景
构建一个**运行在本地机器**上的 Agent 执行框架：执行循环、工具调用、状态管理、持久化全部在本地完成；LLM 推理通过**远程 API**（OpenAI / Claude / DeepSeek / 通义 / 任意 OpenAI 兼容端点）完成。

核心价值：**不关心模型部署，只关心 Agent 如何稳定、可控、可观测地跑完一个复杂任务。**

### 1.2 目标
- **执行循环可靠**：ReAct / Plan-Execute / Function Calling 多模式可切换，循环有明确终止条件与错误恢复。
- **远程 API 接入**：通过 API Key 接入主流云端 LLM，支持 provider 切换与成本统计。
- **工具可扩展**：装饰器注册，JSON Schema 描述，运行时热加载。
- **可观测可回放**：每一步 LLM 调用、工具调用、状态转移都被记录，可 replay。
- **可中断可恢复**：任务中途可暂停、人工介入、从断点继续。

### 1.3 非目标
- 不做本地 LLM 部署集成（Ollama 等仅作为"OpenAI 兼容端点"之一兼容，不专门优化）。
- 不做云端托管 / 多租户。
- 不做分布式多节点调度。

---

## 2. 使用场景
- 开发者：读代码、改文件、跑测试、提 PR 的长链路自动化。
- 文档 / 研究：检索 + 总结 + 成文的多步任务。
- 运维：巡检 + 诊断 + 汇报类 SOP 自动化。

共同特征：**一个任务 → Agent 自主规划 → 多轮工具调用 → 产出结果**。

---

## 3. 功能需求（Functional Requirements）

### FR-1 Agent 执行循环（★ 核心）
- FR-1.1 支持三种执行策略：`react` / `function_calling` / `plan_execute`，通过配置或 CLI 参数切换。
- FR-1.2 循环每一步都是显式状态转移：`THINK → ACT → OBSERVE → THINK …`，状态可打印、可落库、可回放。
- FR-1.3 支持并行工具调用（同一轮 LLM 返回多个 tool_calls 时并发执行）。
- FR-1.4 支持循环终止条件：LLM 输出 final_answer / 达到最大迭代数 / 达到 token 预算 / 用户中断。
- FR-1.5 工具调用失败时将 error 作为 observation 回传给 LLM，由其自我纠错；连续失败 N 次则升级为人工介入。
- FR-1.6 支持上下文压缩：长对话触发阈值后自动摘要旧消息，保留最近 K 轮原文。
- FR-1.7 支持中断（Ctrl+C）与恢复（`agent resume <run_id>`）：当前消息 / 待执行 tool_call 持久化。
- FR-1.8 支持人工介入（HITL）：任意步骤可插入用户审批、用户补充输入。
- FR-1.9 支持子任务 / 子 Agent：将复杂任务拆分成子 Agent run，结果作为工具 observation 返回。

### FR-2 远程 LLM Provider
- FR-2.1 支持 OpenAI / Claude (Anthropic) / OpenAI 兼容端点（DeepSeek / Qwen / Moonshot / OpenRouter / Ollama 等）。
- FR-2.2 API Key 通过环境变量或 `~/.local-agent/config.yaml` 管理。
- FR-2.3 支持流式响应（SSE）。
- FR-2.4 自动重试（429 / 5xx / 网络错误），指数退避。
- FR-2.5 统计每次调用的 prompt / completion tokens 与估算成本。

### FR-3 工具系统
- FR-3.1 `@tool` 装饰器注册，自动从函数签名生成 JSON Schema。
- FR-3.2 内置工具：`read_file` / `write_file` / `edit_file` / `list_dir` / `search_files` / `run_shell` / `http_fetch` / `ask_user` / `finish`。
- FR-3.3 `plugins/` 目录扫描热加载。
- FR-3.4 工具执行超时、并发数可配置。

### FR-4 持久化与可观测
- FR-4.1 每次 run 生成 `run_id`，所有状态转移写入 SQLite。
- FR-4.2 JSONL trace 日志，便于 replay / 分析。
- FR-4.3 `agent trace <run_id>` 回看一次完整执行。
- FR-4.4 成本统计：按 run / 按天聚合。

### FR-5 安全
- FR-5.1 工作目录沙箱（文件工具限制在 workspace 内）。
- FR-5.2 危险工具调用需用户确认；可 `auto_approve` / `--yes`。
- FR-5.3 命令黑名单正则。
- FR-5.4 API Key 不落日志。

### FR-6 Spec 开发模式支持
- FR-6.1 `agent spec init <feature>` 生成 requirements / design / tasks 三件套。
- FR-6.2 `agent spec run <feature>` 解析 `tasks.md`，逐条任务交给 Agent 执行并回写状态。
- FR-6.3 `agent spec review <feature>` 一致性审查报告。

---

## 4. 非功能需求

| 编号 | 分类 | 指标 |
| --- | --- | --- |
| NFR-1 | 可靠 | 单次 run 在工具失败 ≤ 3 次时应能自愈 |
| NFR-2 | 可观测 | 任一 run 可从 trace 完整重建现场 |
| NFR-3 | 性能 | 并发工具调用至少 4 路；循环单步开销 < 50ms（不含 LLM） |
| NFR-4 | 成本 | 支持 token 预算上限，超过即停 |
| NFR-5 | 跨平台 | Windows / macOS / Linux |

---

## 5. 验收标准

1. 仅通过 `OPENAI_API_KEY` 环境变量，`agent run "读取 test.cpp 并生成 README"` 可一次性跑通。
2. 中途 Ctrl+C 后，`agent resume <run_id>` 能从上一步继续。
3. 强制让某个工具连续失败 3 次后，Agent 会触发人工介入提示而非死循环。
4. 执行结束后 `agent trace <run_id>` 能打印完整 THINK/ACT/OBSERVE 链路。
5. 同一 run 输出 `token used / estimated cost`。
6. 切换 provider（OpenAI ↔ Claude ↔ DeepSeek）仅改配置不改代码。

---

## 6. 风险与约束
- 不同 provider 的 tool_calls 字段语义略有差异 → Provider 适配层需做 normalize。
- Claude 的 tool use 与 OpenAI function calling 返回结构不同 → 统一为内部 `ToolCall` 模型。
- 上下文窗口溢出 → 必须实现消息压缩策略。
- 并发工具调用时顺序无关性需由工具自身保证（文档约束）。
