"""M7 ReAct 策略：显式"思考-行动-观察"。"""
from agentloop.strategies.base import Strategy


_PROMPT = """你是一个使用 ReAct 范式工作的 Agent。

在每次调用工具前，先在 content 中用 **Thought:** 开头写一段简短推理（不超过 3 行），
说明你要做什么、为什么。然后通过 function calling 发起工具调用（= Action）。
工具返回会作为 Observation 回到你这里。

规则：
- Thought 必须简短、聚焦下一步
- 不要在 Thought 里复述历史
- 任务完成时调用 `final_answer`
- 默认使用中文回答

多个独立操作可以在同一轮并行发起多个工具调用。"""


class ReActStrategy(Strategy):
    name = "react"

    def default_system_prompt(self) -> str:
        return _PROMPT
