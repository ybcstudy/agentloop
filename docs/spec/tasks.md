# 本地 Agent 系统 - 任务拆解（Tasks）

> 对应文档：`requirements.md` / `design.md`
> 状态：`- [ ]` 待办 · `- [~]` 进行中 · `- [x]` 完成

## M0 · 项目骨架
- [ ] T0.1 初始化 `pyproject.toml`（Python 3.10+，依赖：typer、rich、httpx[http2]、pydantic、loguru、tenacity、sqlmodel、tiktoken）
- [ ] T0.2 建立目录结构（按 design.md §10）
- [ ] T0.3 配置 ruff + pytest + pytest-asyncio
- [ ] T0.4 README 快速上手（API Key 配置 → `agent run "..."`）

---

## M1 · 配置与基础设施
- [ ] T1.1 `config.py` Pydantic 模型：provider / agent / budget / security / logging
- [ ] T1.2 环境变量占位替换（`${OPENAI_API_KEY}`）
- [ ] T1.3 loguru 接入，JSONL trace sink
- [ ] T1.4 `~/.local-agent/` 首次启动自动创建

---

## M2 · 数据模型与状态存储
- [ ] T2.1 `agent/state.py`：`Message` / `ToolCall` / `AgentState` / `RunContext` / `Budget`
- [ ] T2.2 `memory/store.py`：SQLite + SQLModel，建表 runs / steps / tool_calls
- [ ] T2.3 `memory/trace.py`：JSONL 写入 + 读取回放
- [ ] T2.4 `agent trace <run_id>` 命令

**验收**：写入一条 mock run 后可通过 CLI 完整打印 THINK/ACT/OBSERVE 序列。

---

## M3 · LLM Gateway
- [ ] T3.1 `llm/base.py`：`LLMProvider` 协议、`LLMChunk` 归一化模型
- [ ] T3.2 `llm/openai.py`：chat + stream + tool_calls
- [ ] T3.3 `llm/anthropic.py`：content-block 拼装 tool_use / tool_result
- [ ] T3.4 `llm/compat.py`：DeepSeek / Qwen / Moonshot / OpenRouter / Ollama 统一走 OpenAI 兼容
- [ ] T3.5 tenacity 重试（429/5xx/网络）+ 并发 Semaphore
- [ ] T3.6 token 用量回填 + 成本估算（`model_pricing.yaml`）
- [ ] T3.7 VCR 契约测试：每个 provider 录一组真实响应

**验收**：配置切换 3 种 provider，同一任务输出一致的内部 `Message` 结构。

---

## M4 · 工具系统
- [ ] T4.1 `tools/registry.py`：`@tool` 装饰器 + 自动 Schema（pydantic TypeAdapter）
- [ ] T4.2 `tools/executor.py`：asyncio 并发、超时、同文件写锁
- [ ] T4.3 内置工具：`read_file` / `write_file` / `edit_file` / `list_dir` / `search_files`
- [ ] T4.4 内置工具：`run_shell`（跨平台，PowerShell / bash）
- [ ] T4.5 内置工具：`http_fetch`
- [ ] T4.6 内置工具：`ask_user`（HITL 入口）
- [ ] T4.7 内置工具：`finish`（显式终止）
- [ ] T4.8 `tools/loader.py`：`plugins/` 扫描加载
- [ ] T4.9 每个工具单测

---

## M5 · 安全层
- [ ] T5.1 `security/sandbox.py`：路径归一化 + workspace 边界
- [ ] T5.2 `security/blacklist.py`：shell 命令黑名单正则
- [ ] T5.3 `agent/approval.py`：Rich Prompt，支持 `y/n/always/edit`
- [ ] T5.4 `dangerous=True` 标记触发审批

---

## M6 · Agent 执行循环（★ 核心）
- [ ] T6.1 `agent/loop.py`：实现 §4.2 主循环骨架（状态机转移 + step 落库）
- [ ] T6.2 终止判定：final / max_iter / budget / 用户中断
- [ ] T6.3 并行工具调用（asyncio.gather + Semaphore）
- [ ] T6.4 错误分层处理（参数错 / 运行时错 / 超时 / 致命）
- [ ] T6.5 连续失败计数 → 升级 HITL
- [ ] T6.6 `agent/context_manager.py`：token 估算 + 触发压缩 + 摘要生成
- [ ] T6.7 SIGINT 捕获 → PAUSED checkpoint
- [ ] T6.8 `agent resume <run_id>` 从 pending_tool_calls 恢复
- [ ] T6.9 `agent/hitl.py`：retry / skip / edit / abort
- [ ] T6.10 `spawn_subagent` 工具 + 递归深度限制

**验收（对应需求 §5）**：
- 强制让 `write_file` 连续失败 3 次 → 进入 HITL 不死循环 ✅
- 中途 Ctrl+C → resume 从断点继续 ✅
- 长对话触发压缩后仍能正确引用早期结论 ✅

---

## M7 · 执行策略
- [ ] T7.1 `strategies/function_calling.py`：默认策略，依赖原生 tool_calls
- [ ] T7.2 `strategies/react.py`：Thought/Action/Observation 文本格式 + parser
- [ ] T7.3 `strategies/plan_execute.py`：先出 Plan 再逐步执行，Plan 状态写回 RunContext
- [ ] T7.4 策略注册表 `strategy_registry`
- [ ] T7.5 每策略单测（fake LLM）

---

## M8 · CLI 交互
- [ ] T8.1 `agent run "<task>"` 单次执行
- [ ] T8.2 `agent chat` REPL
- [ ] T8.3 `agent resume <run_id>` 
- [ ] T8.4 `agent trace <run_id>` 彩色回放
- [ ] T8.5 `agent runs list` / `agent cost report`
- [ ] T8.6 Rich 渲染：THINK 气泡 / 工具调用面板 / 流式 markdown

---

## M9 · Spec 开发模式支持
- [ ] T9.1 `spec/templates/` 三件套模板
- [ ] T9.2 `agent spec init <feature>`
- [ ] T9.3 `agent spec run <feature>`：解析 tasks.md → 每个任务开子 Agent → 回写勾选状态
- [ ] T9.4 `agent spec review <feature>`：一致性审查报告

---

## M10 · 打包 & 验收
- [ ] T10.1 entry_points: `agent = local_agent.cli:app`
- [ ] T10.2 `pipx install -e .` 全平台验证
- [ ] T10.3 对照 `requirements.md §5` 六项验收标准逐条过
- [ ] T10.4 提供 demo：`examples/hello_spec/`
- [ ] T10.5 CHANGELOG + README 示例（OpenAI / Claude / DeepSeek 三种配置）

---

## 里程碑时间线

| 里程碑 | 预计工时 | 关键交付 |
| --- | --- | --- |
| M0-M2 | 1 天 | 骨架 + 配置 + 状态存储 |
| M3 | 1 天 | 三家 Provider 打通 |
| M4-M5 | 1 天 | 工具 + 安全 |
| **M6 (执行循环)** | **2 天** | **本项目核心** |
| M7 | 1 天 | 三策略 |
| M8-M9 | 1 天 | CLI + Spec |
| M10 | 0.5 天 | 验收 |

**合计约 7.5 人日**（单人全职）。

---

## 关键里程碑判定

- **走通 M6.1～M6.3** 即代表「最小可用 Agent」已跑起来。
- **走通 M6.7～M6.8** 即代表「可中断可恢复」达成，生产可用性上一个台阶。
- **走通 M7.2** 意味着可以跑在无 function calling 能力的模型上。
