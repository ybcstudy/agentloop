"""
M5 审批器
==========
Approver 抽象 + 两个实现：
- ConsoleApprover: 用 rich.prompt 交互询问 y/n/A/q
- AutoApprover:    全部放行（--yes 模式 / 单元测试）

Loop 在 ACTING 前对 requires_approval 的 tool_call 调用 approve()。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal

from rich.console import Console
from rich.prompt import Prompt

from agentloop.models import ToolCall


Decision = Literal["approve", "deny", "approve_all", "quit"]


class Approver(ABC):
    @abstractmethod
    async def approve(self, call: ToolCall) -> Decision:
        ...


class AutoApprover(Approver):
    async def approve(self, call: ToolCall) -> Decision:
        return "approve"


class ConsoleApprover(Approver):
    def __init__(self) -> None:
        self.console = Console()
        self._approve_all = False

    async def approve(self, call: ToolCall) -> Decision:
        if self._approve_all:
            return "approve"
        self.console.print(
            f"\n[bold yellow]⚠  Approval needed[/bold yellow] "
            f"[cyan]{call.name}[/cyan]"
        )
        self.console.print({"arguments": call.arguments})
        choice = Prompt.ask(
            "[bold]Approve?[/bold]",
            choices=["y", "n", "A", "q"],
            default="y",
        )
        if choice == "A":
            self._approve_all = True
            return "approve_all"
        if choice == "n":
            return "deny"
        if choice == "q":
            return "quit"
        return "approve"
