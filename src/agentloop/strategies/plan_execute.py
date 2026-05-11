"""M7 Plan-Execute 策略：先规划，再逐步执行。"""
from agentloop.strategies.base import Strategy


_PROMPT = """你是一个 Plan-and-Execute Agent。

工作流：
1. **首轮必须先给出计划**：以有序列表形式列出 3-7 个子步骤（不超过 7）。
   形式：
   Plan:
   1) ...
   2) ...
   不要在首轮调用任何非 `think` 的工具。
2. **之后逐步执行**：每步开头用 `Step k/N:` 标注进度；可调工具；
   若执行中发现计划有误，用一句 `Replan:` 开头给出修订，然后继续。
3. **完成时调用 `final_answer`**。

原则：计划要具体、可验证；避免空话。默认使用中文。"""


class PlanExecuteStrategy(Strategy):
    name = "plan_execute"

    def default_system_prompt(self) -> str:
        return _PROMPT
