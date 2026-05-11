"""
M2 数据模型
============
统一内存模型，供循环 / 策略 / 网关 / Store / Trace 共用。
外部协议（OpenAI / Anthropic）的差异在 llm/*_provider.py 里做序列化。
"""
from __future__ import annotations

import time
import uuid
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


# ---- id 工厂 ----
def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# ======================================================================
# 消息
# ======================================================================
Role = Literal["system", "user", "assistant", "tool"]


class ToolCall(BaseModel):
    """LLM 请求执行一个工具。"""
    id: str = Field(default_factory=lambda: _uid("tc"))
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    """工具执行产生的观测值，回写给 LLM。"""
    tool_call_id: str
    name: str
    ok: bool = True
    content: str = ""
    error: Optional[str] = None
    duration_ms: int = 0
    truncated: bool = False


class Message(BaseModel):
    """
    统一消息结构。
    - assistant 消息可能带 tool_calls（模型要求调用工具）
    - tool 消息携带 tool_result（工具的观测值）
    """
    role: Role
    content: Optional[str] = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_result: Optional[ToolResult] = None
    # 元数据（不参与模型输入）
    created_at: float = Field(default_factory=lambda: time.time())


# ======================================================================
# 状态机
# ======================================================================
class LoopState(str, Enum):
    IDLE = "idle"
    THINKING = "thinking"
    AWAITING_APPROVAL = "awaiting_approval"
    ACTING = "acting"
    OBSERVING = "observing"
    COMPRESSING = "compressing"
    HITL = "hitl"
    PAUSED = "paused"
    DONE = "done"
    FAILED = "failed"


# ======================================================================
# Usage / Budget
# ======================================================================
class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        self.cost_usd += other.cost_usd


# ======================================================================
# Run / Step
# ======================================================================
class RunRequest(BaseModel):
    """一次 `alp run` 的输入。"""
    goal: str
    strategy: Optional[str] = None           # 覆盖 config
    max_iterations: Optional[int] = None     # 覆盖 budget
    tools: Optional[list[str]] = None        # 白名单；None = 全部已注册
    system_prompt: Optional[str] = None
    parent_run_id: Optional[str] = None      # 子 Agent 时有值


class Run(BaseModel):
    id: str = Field(default_factory=lambda: _uid("run"))
    goal: str
    strategy: str = "function_calling"
    state: LoopState = LoopState.IDLE
    started_at: float = Field(default_factory=lambda: time.time())
    ended_at: Optional[float] = None
    final_answer: Optional[str] = None
    error: Optional[str] = None
    usage: Usage = Field(default_factory=Usage)
    iteration: int = 0
    parent_run_id: Optional[str] = None


class Step(BaseModel):
    """一个 thinking → acting → observing 的三元组记录。"""
    id: str = Field(default_factory=lambda: _uid("stp"))
    run_id: str
    index: int
    state_before: LoopState
    state_after: LoopState
    thought: Optional[str] = None                # LLM 的推理文本
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_results: list[ToolResult] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    started_at: float = Field(default_factory=lambda: time.time())
    ended_at: Optional[float] = None


# ======================================================================
# 工具 Schema
# ======================================================================
class ToolSchema(BaseModel):
    """内存中的工具描述。序列化到 provider 时按需转换。"""
    name: str
    description: str
    parameters: dict[str, Any]      # JSON Schema
    requires_approval: bool = False
    side_effect: Literal["read", "write", "network", "exec"] = "read"
