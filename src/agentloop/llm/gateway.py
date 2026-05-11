"""
M3 Gateway
===========
- 按 config.provider.type 选择 Provider 实例
- 提供统一 chat() 给 loop 调用
- 做 retry（tenacity）+ 错误包装
"""
from __future__ import annotations

from typing import Optional

from loguru import logger
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from agentloop.config import Config
from agentloop.llm.base import ChatResponse, LLMProvider
from agentloop.models import Message, ToolSchema


class LLMError(Exception):
    """通用 LLM 失败。"""


class RateLimitError(LLMError):
    pass


class LLMGateway:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.provider: LLMProvider = self._make_provider()

    def _make_provider(self) -> LLMProvider:
        t = self.cfg.provider.type
        if t == "openai":
            from agentloop.llm.openai_provider import OpenAIProvider
            return OpenAIProvider(self.cfg.provider)
        if t == "anthropic":
            from agentloop.llm.anthropic_provider import AnthropicProvider
            return AnthropicProvider(self.cfg.provider)
        if t == "openai_compat":
            from agentloop.llm.openai_compat import OpenAICompatProvider
            return OpenAICompatProvider(self.cfg.provider)
        raise ValueError(f"unknown provider type: {t}")

    async def chat(
        self,
        messages: list[Message],
        tools: Optional[list[ToolSchema]] = None,
        *,
        temperature: float = 0.7,
        parallel_tool_calls: bool = True,
    ) -> ChatResponse:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self.cfg.provider.max_retries),
            wait=wait_exponential(multiplier=1, min=1, max=10),
            retry=retry_if_exception_type((RateLimitError, LLMError)),
            reraise=True,
        ):
            with attempt:
                return await self.provider.chat(
                    messages, tools,
                    temperature=temperature,
                    parallel_tool_calls=parallel_tool_calls,
                )
        raise LLMError("unreachable")

    def count_tokens(self, messages: list[Message]) -> int:
        return self.provider.count_tokens(messages)

    def context_window(self) -> int:
        return self.provider.context_window()
