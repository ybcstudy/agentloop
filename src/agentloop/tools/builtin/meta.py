"""
内置工具：元工具
=================
- final_answer: Agent 通过调用这个工具声明"完成了"，loop 看到后进入 DONE。
- think:       纯思考（不产生副作用），某些策略里会用到。
"""
from __future__ import annotations

from agentloop.tools.decorator import tool


@tool("final_answer", side_effect="read")
async def final_answer(answer: str) -> str:
    """
    向用户给出最终答案。调用此工具即表示任务已完成。
    参数:
      answer: 给用户看的最终回答（markdown 支持）
    """
    return answer


@tool("think", side_effect="read")
async def think(thought: str) -> str:
    """
    记录一段推理，不产生副作用。用于把复杂思考写成显式记忆。
    """
    return f"[thought recorded] {thought[:200]}"
