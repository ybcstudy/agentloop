"""
M4 @tool 装饰器
================
用法：
    @tool("fs.read", "读取文件", side_effect="read")
    async def read_file(path: str) -> str:
        ...

自动从函数签名（类型注解 + docstring）生成 JSON Schema。
"""
from __future__ import annotations

import inspect
from typing import Any, Callable, Literal, Optional, get_args, get_origin

from agentloop.models import ToolSchema
from agentloop.tools.registry import Registry, ToolEntry, default_registry


_PY_TO_JSON = {
    str: "string", int: "integer", float: "number",
    bool: "boolean", list: "array", dict: "object",
}


def _py_type_to_schema(tp: Any) -> dict:
    if tp in _PY_TO_JSON:
        return {"type": _PY_TO_JSON[tp]}
    origin = get_origin(tp)
    args = get_args(tp)
    if origin is list:
        item = args[0] if args else str
        return {"type": "array", "items": _py_type_to_schema(item)}
    if origin is dict:
        return {"type": "object"}
    if origin is Literal:
        return {"type": "string", "enum": list(args)}
    # Optional[X] => Union[X, None]
    if origin is type(None) or origin is Optional:
        return {"type": "string"}
    if args and type(None) in args:
        non_none = [a for a in args if a is not type(None)]
        if non_none:
            return _py_type_to_schema(non_none[0])
    return {"type": "string"}


def _build_schema(fn: Callable, name: str, description: str) -> dict:
    sig = inspect.signature(fn)
    props: dict[str, dict] = {}
    required: list[str] = []
    for pname, param in sig.parameters.items():
        if pname in ("self", "cls", "ctx"):
            continue
        ann = param.annotation if param.annotation is not inspect._empty else str
        props[pname] = _py_type_to_schema(ann)
        if param.default is inspect._empty:
            required.append(pname)
    schema = {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }
    return schema


def tool(
    name: str,
    description: str = "",
    *,
    side_effect: Literal["read", "write", "network", "exec"] = "read",
    requires_approval: bool = False,
    resource_key: Optional[str] = None,
    registry: Registry = default_registry,
):
    """把 async 函数注册为一个工具。"""
    def decorator(fn: Callable):
        desc = description or (inspect.getdoc(fn) or "").strip()
        params = _build_schema(fn, name, desc)
        schema = ToolSchema(
            name=name, description=desc, parameters=params,
            requires_approval=requires_approval, side_effect=side_effect,
        )
        registry.register(ToolEntry(schema=schema, fn=fn, resource_key=resource_key))
        return fn
    return decorator
