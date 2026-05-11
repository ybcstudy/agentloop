"""
M3 OpenAI Provider
===================
使用 httpx 直连 /chat/completions 接口，不引入 openai-python 依赖。
"""
from __future__ import annotations

import json
from typing import Optional

import httpx

from agentloop.config import ProviderConfig
from agentloop.llm.base import ChatResponse, LLMProvider
from agentloop.models import Message, ToolCall, ToolSchema, Usage


# 粗略价格表（USD / 1K tokens），仅用于成本估算，不精确
_PRICE = {
    "gpt-4o-mini":       (0.00015, 0.0006),
    "gpt-4o":            (0.0025, 0.01),
    "gpt-4-turbo":       (0.01, 0.03),
    "gpt-3.5-turbo":     (0.0005, 0.0015),
}

_CTX = {
    "gpt-4o-mini": 128_000,
    "gpt-4o": 128_000,
    "gpt-4-turbo": 128_000,
    "gpt-3.5-turbo": 16_385,
}


def _to_openai_msgs(msgs: list[Message]) -> list[dict]:
    out = []
    for m in msgs:
        if m.role == "tool" and m.tool_result:
            out.append({
                "role": "tool",
                "tool_call_id": m.tool_result.tool_call_id,
                "content": m.tool_result.content if m.tool_result.ok
                           else f"[ERROR] {m.tool_result.error}",
            })
        elif m.role == "assistant" and m.tool_calls:
            out.append({
                "role": "assistant",
                "content": m.content or "",
                "tool_calls": [{
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": json.dumps(tc.arguments, ensure_ascii=False)},
                } for tc in m.tool_calls],
            })
        else:
            out.append({"role": m.role, "content": m.content or ""})
    return out


def _to_openai_tools(tools: list[ToolSchema]) -> list[dict]:
    return [{
        "type": "function",
        "function": {
            "name": t.name,
            "description": t.description,
            "parameters": t.parameters,
        }
    } for t in tools]


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, cfg: ProviderConfig):
        self.cfg = cfg
        self.base_url = (cfg.base_url or "https://api.openai.com/v1").rstrip("/")
        self._enc = None  # lazy tiktoken

    def _headers(self) -> dict:
        key = self.cfg.resolve_api_key() or ""
        return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    async def chat(
        self,
        messages: list[Message],
        tools: Optional[list[ToolSchema]] = None,
        *,
        temperature: float = 0.7,
        parallel_tool_calls: bool = True,
        stream: bool = False,
    ) -> ChatResponse:
        payload: dict = {
            "model": self.cfg.model,
            "messages": _to_openai_msgs(messages),
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = _to_openai_tools(tools)
            payload["parallel_tool_calls"] = parallel_tool_calls

        async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(), json=payload,
            )
            if resp.status_code == 429:
                from agentloop.llm.gateway import RateLimitError
                raise RateLimitError(resp.text)
            if resp.status_code >= 400:
                from agentloop.llm.gateway import LLMError
                raise LLMError(f"openai {resp.status_code}: {resp.text}")
            data = resp.json()

        choice = data["choices"][0]
        msg = choice["message"]
        finish = choice.get("finish_reason", "stop")

        tool_calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc["function"]
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"__raw__": fn.get("arguments")}
            tool_calls.append(ToolCall(id=tc["id"], name=fn["name"], arguments=args))

        out_msg = Message(
            role="assistant",
            content=msg.get("content"),
            tool_calls=tool_calls,
        )
        usage_raw = data.get("usage") or {}
        pt = usage_raw.get("prompt_tokens", 0)
        ct = usage_raw.get("completion_tokens", 0)
        usage = Usage(
            prompt_tokens=pt, completion_tokens=ct,
            total_tokens=pt + ct,
            cost_usd=self._estimate_cost(pt, ct),
        )
        return ChatResponse(message=out_msg, usage=usage, finish_reason=finish, raw=data)

    def _estimate_cost(self, pt: int, ct: int) -> float:
        key = self.cfg.model
        pin, pout = _PRICE.get(key, (0.0, 0.0))
        return (pt / 1000) * pin + (ct / 1000) * pout

    def count_tokens(self, messages: list[Message]) -> int:
        try:
            import tiktoken
            if self._enc is None:
                try:
                    self._enc = tiktoken.encoding_for_model(self.cfg.model)
                except KeyError:
                    self._enc = tiktoken.get_encoding("cl100k_base")
            text = "\n".join((m.content or "") for m in messages)
            return len(self._enc.encode(text)) + 4 * len(messages)
        except Exception:
            # 兜底：粗略估 4 char / token
            return sum(len(m.content or "") for m in messages) // 4

    def context_window(self) -> int:
        return _CTX.get(self.cfg.model, 128_000)
