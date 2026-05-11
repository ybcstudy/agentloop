"""
M3 Provider 抽象
=================
LLMProvider 定义最小契约：拿一堆 Message + 工具 schema，返回 assistant Message + usage。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

from agentloop.models import Message, ToolSchema, Usage


@dataclass
class ChatResponse:
    message: Message                 # assistant 消息（可能带 tool_calls）
    usage: Usage
    finish_reason: str = "stop"      # stop | tool_calls | length | content_filter | error
    raw: Optional[dict] = None


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSchema] | None = None,
        *,
        temperature: float = 0.7,
        parallel_tool_calls: bool = True,
        stream: bool = False,
    ) -> ChatResponse:
        ...

    @abstractmethod
    def count_tokens(self, messages: list[Message]) -> int:
        ...

    @abstractmethod
    def context_window(self) -> int:
        ...
