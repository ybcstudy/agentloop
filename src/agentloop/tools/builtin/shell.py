"""
内置工具：shell 命令
=====================
- shell.exec: 只允许白名单命令，且经过黑名单过滤
- 所有命令都是 requires_approval（在 CLI --yes 下才会自动过）
"""
from __future__ import annotations

import asyncio
import shlex
from pathlib import Path

from agentloop.security.sandbox import get_workspace, is_command_allowed
from agentloop.tools.decorator import tool


@tool("shell.exec", side_effect="exec", requires_approval=True, resource_key="shell")
async def shell_exec(command: str, timeout_s: int = 30) -> str:
    """
    在工作区内执行一条 shell 命令。必须通过白名单检查。
    输出包括 stdout + stderr + exit_code。
    """
    ok, reason = is_command_allowed(command)
    if not ok:
        return f"[refused] {reason}"

    cwd = get_workspace()
    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except asyncio.TimeoutError:
            proc.kill()
            return f"[timeout] killed after {timeout_s}s"

        out = (stdout or b"").decode("utf-8", errors="replace")
        err = (stderr or b"").decode("utf-8", errors="replace")
        return (
            f"$ {command}\n"
            f"[exit={proc.returncode}]\n"
            f"--- stdout ---\n{out}\n"
            f"--- stderr ---\n{err}"
        ).strip()
    except Exception as e:
        return f"[error] {type(e).__name__}: {e}"
