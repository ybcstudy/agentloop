"""
M9 Spec 开发模式
=================
三段闭环：requirements → design → tasks → code

本模块本质是对 AgentRunner 的薄封装，给它喂不同的 system prompt +
限定工具白名单（只允许读 fs + 写 docs/spec/*.md）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

from rich.console import Console

from agentloop.config import Config
from agentloop.llm.gateway import LLMGateway
from agentloop.loop.runner import AgentRunner
from agentloop.models import RunRequest
from agentloop.security.approval import AutoApprover, ConsoleApprover
from agentloop.security.sandbox import ensure_in_workspace
from agentloop.store import Store
from agentloop.tools.registry import default_registry
from agentloop.trace import Trace


Stage = Literal["requirements", "design", "tasks"]


_REQ_PROMPT = """你是 Spec 开发模式的 [需求分析] 助手。

任务：基于用户给出的主题，输出 `docs/spec/requirements.md`。
内容结构（中文）：
1. 背景与目标（2-4 句）
2. 目标用户与场景
3. 功能需求 FR-1..FR-N（每条包含：id、描述、优先级 P0/P1/P2、验收点）
4. 非功能需求 NFR（性能/安全/可扩展性/可观测性）
5. 范围边界（In-Scope / Out-of-Scope）
6. 关键风险与假设

风格：简洁、可验证、避免空话。使用 markdown。
写完调 `final_answer` 给出一句话总结。"""

_DESIGN_PROMPT = """你是 Spec 开发模式的 [方案设计] 助手。

任务：先用 `fs.read` 读取 `docs/spec/requirements.md`，然后输出 `docs/spec/design.md`。
内容结构（中文）：
1. 架构概览（组件图用 mermaid）
2. 模块划分：每个模块的职责、接口、与其他模块的关系
3. 数据模型（关键结构体 + schema）
4. 关键流程（主流程的伪代码或时序图）
5. 关键设计决策（决策 + 原因 + 被否方案）
6. 技术栈与依赖
7. 对需求的可追溯性：每条需求 ↔ 设计响应

如果 requirements.md 缺失，先提示用户并停止。
写完调 `final_answer`。"""

_TASKS_PROMPT = """你是 Spec 开发模式的 [任务拆解] 助手。

任务：先用 `fs.read` 读取 `docs/spec/design.md`，然后输出 `docs/spec/tasks.md`。
内容结构（中文）：
- 按里程碑分组：M0/M1/.../Mn，每个里程碑 1-5 个任务
- 每个任务给：
  - 任务名
  - 输入（依赖什么模块/文档）
  - 产出（要交付的文件清单）
  - 验收标准（怎么知道做完了）
  - 预估工作量（小/中/大）
- 最后给出总预估（人·日）

如果 design.md 缺失，先提示用户并停止。
写完调 `final_answer`。"""


def _build_goal(stage: Stage, topic: Optional[str]) -> str:
    if stage == "requirements":
        return f"为主题「{topic}」生成 docs/spec/requirements.md，内容要覆盖目标/用户/FR/NFR/边界/风险。"
    if stage == "design":
        return "读取 docs/spec/requirements.md，生成 docs/spec/design.md。"
    return "读取 docs/spec/design.md，生成 docs/spec/tasks.md。"


def _prompt(stage: Stage) -> str:
    return {"requirements": _REQ_PROMPT, "design": _DESIGN_PROMPT, "tasks": _TASKS_PROMPT}[stage]


async def run_spec_stage(
    cfg: Config,
    stage: Stage,
    topic: Optional[str] = None,
) -> None:
    console = Console()
    # 确保 docs/spec 目录存在
    ensure_in_workspace("docs/spec").mkdir(parents=True, exist_ok=True)

    store = Store(cfg.db_path())
    trace = Trace(cfg.logs_path() / "trace.jsonl")
    gateway = LLMGateway(cfg)
    approver = AutoApprover() if cfg.safety.auto_approve else ConsoleApprover()
    runner = AgentRunner(cfg, gateway, default_registry, store, trace, approver)

    req = RunRequest(
        goal=_build_goal(stage, topic),
        strategy="plan_execute",
        system_prompt=_prompt(stage),
        tools=["fs.read", "fs.write", "fs.list", "think", "final_answer"],
    )
    console.print(f"[bold cyan]spec {stage}[/bold cyan]  →  docs/spec/{stage}.md")
    result = await runner.run(req)
    if result.final_answer:
        console.print(result.final_answer)
    console.print(f"[dim]run_id={result.id} state={result.state.value}[/dim]")
    trace.close()
    store.close()
