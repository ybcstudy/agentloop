"""M7 策略抽象。"""
from __future__ import annotations

from abc import ABC, abstractmethod


class Strategy(ABC):
    name: str = "base"

    @abstractmethod
    def default_system_prompt(self) -> str:
        ...
