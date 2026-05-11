"""
M6 预算守护
============
四维预算：迭代次数 / token / 成本 / 墙钟。
任一触顶 → BudgetExceeded → loop 进入 FAILED 并给出原因。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from agentloop.config import BudgetConfig
from agentloop.models import Usage


class BudgetExceeded(Exception):
    pass


@dataclass
class Budget:
    cfg: BudgetConfig
    started_at: float
    iteration: int = 0
    usage: Usage = None  # type: ignore

    @classmethod
    def new(cls, cfg: BudgetConfig) -> "Budget":
        return cls(cfg=cfg, started_at=time.time(), usage=Usage())

    def tick_iteration(self) -> None:
        self.iteration += 1
        if self.iteration > self.cfg.max_iterations:
            raise BudgetExceeded(f"max_iterations={self.cfg.max_iterations}")

    def add_usage(self, u: Usage) -> None:
        self.usage.add(u)
        if self.usage.total_tokens > self.cfg.max_tokens:
            raise BudgetExceeded(f"max_tokens={self.cfg.max_tokens}")
        if self.usage.cost_usd > self.cfg.max_usd:
            raise BudgetExceeded(f"max_usd={self.cfg.max_usd:.2f}")

    def check_wall(self) -> None:
        elapsed = time.time() - self.started_at
        if elapsed > self.cfg.max_wall_seconds:
            raise BudgetExceeded(f"max_wall_seconds={self.cfg.max_wall_seconds}")
