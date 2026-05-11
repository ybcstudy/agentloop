"""
M3 Anthropic Claude Provider
=============================
直连 /v1/messages。Claude 与 OpenAI 的关键差异：
- system 不能放进 messages，要单独作为顶层字段
- tool_use / tool_result 块嵌在 content 列表里
- 没有原生 parallel_tool_calls 开关（一次 assistant 可以返回多个 tool_use 块即天然并行）
"""
from __future__ import annotations

import json
from typing import Optional

import httpx

from agentloop.config import ProviderConfig
from agentloop.llm.base import ChatResponse, LLMProvider
from agentloop.models import Message, ToolCall, ToolSchema, Usage


_PRICE = {
    "claude-3-5-sonnet-20241022": (0.003, 0.015),
    "claude-3-5-haiku-20241022":  (0.00080, 0.004),
    "claude-3-opus-20240229":     (0.015, 0.075),
}
_CTX = {"_default": 200_000}


def _split_system(msgs: list[Message]) -> tuple[str, list[Message]]:
    sys_texts = [m.content for m in msgs if m.role == "system" and m.content]
    rest = [m for m in msgs if m.role != "system"]
    return ("\n\n".join(sys_texts), rest)


def _to_anthropic_msgs(msgs: list[Message]) -> list[dict]:
    out = []
    for m in msgs:
        if m.role == "tool" and m.tool_result:
            out.append({
                "role": "user",
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": m.tool_result.tool_call_id,
                    "content": m.tool_result.content if m.tool_result.ok
                               else f"[ERROR] {m.tool_result.error}",
                    "is_error": not m.tool_result.ok,
                }],
            })
        elif m.role == "assistant":
            blocks: list[dict] = []
            if m.content:
                blocks.append({"type": "text", "text": m.content})
            for tc in m.tool_calls:
                blocks.append({
                    "type": "tool_use", "id": tc.id,
                    "name": tc.name, "input": tc.arguments,
                })
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
        else:  # user
            out.append({"role": "user", "content": m.content or ""})
    return out


def _to_anthropic_tools(tools: list[ToolSchema]) -> list[dict]:
    return [{
        "name": t.name,
        "description": t.description,
        "input_schema": t.parameters,
    } for t in tools]


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, cfg: ProviderConfig):
        self.cfg = cfg
        self.base_url = (cfg.base_url or "https://api.anthropic.com").rstrip("/")

    def _headers(self) -> dict:
        key = self.cfg.resolve_api_key() or ""
        return {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    async def chat(
        self,
        messages: list[Message],
        tools: Optional[list[ToolSchema]] = None,
        *,
        temperature: float = 0.7,
        parallel_tool_calls: bool = True,
        stream: bool = False,
    ) -> ChatResponse:
        system, rest = _split_system(messages)
        payload: dict = {
            "model": self.cfg.model,
            "max_tokens": 4096,
            "temperature": temperature,
            "messages": _to_anthropic_msgs(rest),
        }
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = _to_anthropic_tools(tools)

        async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as client:
            resp = await client.post(
                f"{self.base_url}/v1/messages",
                headers=self._headers(), json=payload,
            )
            if resp.status_code == 429:
                from agentloop.llm.gateway import RateLimitError
                raise RateLimitError(resp.text)
            if resp.status_code >= 400:
                from agentloop.llm.gateway import LLMError
                raise LLMError(f"anthropic {resp.status_code}: {resp.text}")
            data = resp.json()

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in data.get("content", []):
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                tool_calls.append(ToolCall(
                    id=block["id"], name=block["name"],
                    arguments=block.get("input") or {},
                ))
        out_msg = Message(
            role="assistant",
            content="\n".join(text_parts) if text_parts else None,
            tool_calls=tool_calls,
        )
        finish = data.get("stop_reason", "end_turn")
        if finish == "tool_use":
            finish = "tool_calls"

        u = data.get("usage") or {}
        pt = u.get("input_tokens", 0)
        ct = u.get("output_tokens", 0)
        pin, pout = _PRICE.get(self.cfg.model, (0.0, 0.0))
        usage = Usage(
            prompt_tokens=pt, completion_tokens=ct, total_tokens=pt + ct,
            cost_usd=(pt / 1000) * pin + (ct / 1000) * pout,
        )
        return ChatResponse(message=out_msg, usage=usage, finish_reason=finish, raw=data)

    def count_tokens(self, messages: list[Message]) -> int:
        # Anthropic 没有本地 tokenizer，这里用粗估
        return sum(len(m.content or "") for m in messages) // 4

    def context_window(self) -> int:
        return _CTX["_default"]
