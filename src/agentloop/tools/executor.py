"""
M4 工具执行器
==============
职责：
1. 并发执行多个 ToolCall（asyncio.gather + Semaphore）
2. 同 resource_key 的调用用 Lock 互斥（避免文件冲突）
3. 超时控制
4. 错误包装成 ToolResult(ok=False)，不抛出 → 让 LLM 看到错误并自愈
5. 长输出截断
"""
from __future__ import annotations

import asyncio
import time
import traceback
from typing import Optional

from loguru import logger

from agentloop.models import ToolCall, ToolResult
from agentloop.tools.registry import Registry


_MAX_CONTENT = 8000      # 单个工具输出超过就截断
_DEFAULT_TIMEOUT_S = 60


class ToolExecutor:
    def __init__(self, registry: Registry, max_parallel: int = 4, default_timeout_s: int = _DEFAULT_TIMEOUT_S):
        self.registry = registry
        self._sem = asyncio.Semaphore(max_parallel)
        self._locks: dict[str, asyncio.Lock] = {}
        self._timeout_s = default_timeout_s

    def _lock_for(self, key: Optional[str]) -> Optional[asyncio.Lock]:
        if not key:
            return None
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    async def run_one(self, call: ToolCall) -> ToolResult:
        t0 = time.time()
        entry = self.registry.get(call.name)
        if entry is None:
            return ToolResult(
                tool_call_id=call.id, name=call.name, ok=False,
                error=f"tool '{call.name}' not found",
                duration_ms=int((time.time() - t0) * 1000),
            )

        async def _do() -> ToolResult:
            try:
                result = await asyncio.wait_for(
                    entry.fn(**(call.arguments or {})),
                    timeout=self._timeout_s,
                )
                content = str(result) if result is not None else ""
                truncated = False
                if len(content) > _MAX_CONTENT:
                    content = content[:_MAX_CONTENT] + f"\n...[truncated {len(content) - _MAX_CONTENT} chars]"
                    truncated = True
                return ToolResult(
                    tool_call_id=call.id, name=call.name,
                    ok=True, content=content, truncated=truncated,
                    duration_ms=int((time.time() - t0) * 1000),
                )
            except asyncio.TimeoutError:
                return ToolResult(
                    tool_call_id=call.id, name=call.name, ok=False,
                    error=f"timeout after {self._timeout_s}s",
                    duration_ms=int((time.time() - t0) * 1000),
                )
            except TypeError as e:  # 参数错
                return ToolResult(
                    tool_call_id=call.id, name=call.name, ok=False,
                    error=f"bad arguments: {e}",
                    duration_ms=int((time.time() - t0) * 1000),
                )
            except Exception as e:
                logger.exception("tool {} raised", call.name)
                return ToolResult(
                    tool_call_id=call.id, name=call.name, ok=False,
                    error=f"{type(e).__name__}: {e}",
                    duration_ms=int((time.time() - t0) * 1000),
                )

        async with self._sem:
            lock = self._lock_for(entry.resource_key)
            if lock is not None:
                async with lock:
                    return await _do()
            return await _do()

    async def run_many(self, calls: list[ToolCall]) -> list[ToolResult]:
        if not calls:
            return []
        # 按顺序返回（与 calls 对齐），但并发执行
        return await asyncio.gather(*[self.run_one(c) for c in calls])
