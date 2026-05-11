"""
M4 工具注册表
==============
把能力做成数据声明（ToolSchema + async 回调）。
循环/策略/网关都只依赖 Registry，不依赖具体工具实现。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from agentloop.models import ToolSchema


ToolFn = Callable[..., Awaitable[Any]]


@dataclass
class ToolEntry:
    schema: ToolSchema
    fn: ToolFn
    resource_key: Optional[str] = None   # 同 key 互斥（如 "fs" / "shell"）


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolEntry] = {}

    def register(self, entry: ToolEntry) -> None:
        if entry.schema.name in self._tools:
            raise ValueError(f"tool {entry.schema.name} already registered")
        self._tools[entry.schema.name] = entry

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> Optional[ToolEntry]:
        return self._tools.get(name)

    def all_schemas(self, names: Optional[list[str]] = None) -> list[ToolSchema]:
        if names is None:
            return [t.schema for t in self._tools.values()]
        return [self._tools[n].schema for n in names if n in self._tools]

    def list_names(self) -> list[str]:
        return sorted(self._tools.keys())


# 全局默认注册表（内置工具注册到这里）
default_registry = Registry()
