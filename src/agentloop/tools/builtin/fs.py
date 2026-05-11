"""
内置工具：文件系统
===================
所有路径都必须在 workspace 根之内（由 security.sandbox 检查）。
"""
from __future__ import annotations

import os
from pathlib import Path

from agentloop.security.sandbox import ensure_in_workspace
from agentloop.tools.decorator import tool


@tool("fs.read", side_effect="read", resource_key="fs")
async def fs_read(path: str, max_bytes: int = 64_000) -> str:
    """读取文本文件内容。path 必须位于工作区内。"""
    p = ensure_in_workspace(path)
    if not p.exists():
        return f"[not found] {p}"
    if not p.is_file():
        return f"[not a file] {p}"
    data = p.read_bytes()[:max_bytes]
    try:
        return data.decode("utf-8", errors="replace")
    except Exception:
        return f"[binary, {len(data)} bytes]"


@tool("fs.write", side_effect="write", requires_approval=True, resource_key="fs")
async def fs_write(path: str, content: str, mode: str = "overwrite") -> str:
    """
    写入文本文件。mode: overwrite | append。
    写入前必须经过审批（requires_approval）。
    """
    p = ensure_in_workspace(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if mode == "append":
        with open(p, "a", encoding="utf-8") as f:
            f.write(content)
    else:
        p.write_text(content, encoding="utf-8")
    return f"wrote {len(content)} chars to {p}"


@tool("fs.list", side_effect="read", resource_key="fs")
async def fs_list(path: str = ".", recursive: bool = False) -> str:
    """列出目录内容。"""
    p = ensure_in_workspace(path)
    if not p.exists() or not p.is_dir():
        return f"[not a dir] {p}"
    items = []
    if recursive:
        for root, dirs, files in os.walk(p):
            for f in files:
                items.append(os.path.join(root, f))
    else:
        items = [str(x.name) + ("/" if x.is_dir() else "") for x in sorted(p.iterdir())]
    return "\n".join(items[:500]) or "[empty]"


@tool("fs.delete", side_effect="write", requires_approval=True, resource_key="fs")
async def fs_delete(path: str) -> str:
    """删除单个文件（不支持目录，必须审批）。"""
    p = ensure_in_workspace(path)
    if p.is_dir():
        return f"[refuse] {p} is a directory; delete not supported"
    if not p.exists():
        return f"[not found] {p}"
    p.unlink()
    return f"deleted {p}"
