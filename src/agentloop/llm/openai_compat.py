"""
M3 OpenAI 兼容 Provider (DeepSeek / Qwen / Moonshot / Ollama / vLLM)
===================================================================
与 OpenAIProvider 几乎相同，区别只在于 base_url 必须由 config 提供，
价格 / 上下文窗口从 provider 配置里读取（若没配就给默认值）。
"""
from __future__ import annotations

from typing import Optional

from agentloop.config import ProviderConfig
from agentloop.llm.openai_provider import OpenAIProvider


class OpenAICompatProvider(OpenAIProvider):
    name = "openai_compat"

    def __init__(self, cfg: ProviderConfig):
        if not cfg.base_url:
            raise ValueError(
                "openai_compat 必须在 config 里显式指定 provider.base_url，"
                "例如 https://api.deepseek.com/v1"
            )
        super().__init__(cfg)

    def context_window(self) -> int:
        # OpenAI 兼容服务差异很大，给一个保守默认
        return 32_000

    def _estimate_cost(self, pt: int, ct: int) -> float:
        # 第三方服务成本不可知，给 0；用户可在 config 里自己扩展
        return 0.0
