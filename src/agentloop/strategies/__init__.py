"""
M7 执行策略
============
策略目前只通过"系统提示词"定制 Agent 的思考风格，
后续可扩展为接管 thinking 步骤。

- function_calling: 默认，信任 LLM 原生工具调用
- react:            提示词引导 Thought → Action → Observation
- plan_execute:     提示词引导先规划再执行，执行中可替换工具
"""
from agentloop.strategies.base import Strategy
from agentloop.strategies.function_calling import FunctionCallingStrategy
from agentloop.strategies.react import ReActStrategy
from agentloop.strategies.plan_execute import PlanExecuteStrategy


_REGISTRY: dict[str, Strategy] = {
    "function_calling": FunctionCallingStrategy(),
    "react": ReActStrategy(),
    "plan_execute": PlanExecuteStrategy(),
}


def get_strategy(name: str) -> Strategy:
    if name not in _REGISTRY:
        raise ValueError(f"unknown strategy: {name}; known={list(_REGISTRY)}")
    return _REGISTRY[name]


__all__ = ["Strategy", "get_strategy"]
