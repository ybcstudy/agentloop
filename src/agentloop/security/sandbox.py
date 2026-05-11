"""
M5 沙箱
========
进程级配置（非全局 state 没办法，工具是通过装饰器直接拿配置；
CLI 在启动时调 configure() 注入 workspace 与黑/白名单）。

职责：
- 路径穿越检查（ensure_in_workspace）
- shell 命令白/黑名单（is_command_allowed）
"""
from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Optional

from agentloop.config import SafetyConfig


_cfg: Optional[SafetyConfig] = None
_workspace: Path = Path.cwd().resolve()


def configure(cfg: SafetyConfig, workspace: Optional[str] = None) -> None:
    global _cfg, _workspace
    _cfg = cfg
    ws = workspace or cfg.workspace or "."
    _workspace = Path(os.path.abspath(os.path.expanduser(ws))).resolve()


def get_workspace() -> Path:
    return _workspace


def get_safety() -> SafetyConfig:
    return _cfg or SafetyConfig()


def ensure_in_workspace(p: str | Path) -> Path:
    """把传入路径 resolve 后检查必须在 workspace 内，否则抛 PermissionError。"""
    raw = Path(p)
    full = (raw if raw.is_absolute() else (_workspace / raw)).resolve()
    try:
        full.relative_to(_workspace)
    except ValueError:
        raise PermissionError(f"path {full} escapes workspace {_workspace}")
    return full


def is_command_allowed(cmd: str) -> tuple[bool, str]:
    """返回 (allowed, reason)。"""
    cfg = get_safety()
    cmd_s = cmd.strip()
    # 黑名单（子串匹配，覆盖危险片段）
    for bad in cfg.shell_deny:
        if bad in cmd_s:
            return (False, f"denied by deny-list: contains '{bad}'")
    # 白名单：取首 token（或双 token 如 "git status"）必须命中
    try:
        tokens = shlex.split(cmd_s)
    except ValueError:
        return (False, "unparseable command")
    if not tokens:
        return (False, "empty command")
    head1 = tokens[0]
    head2 = " ".join(tokens[:2]) if len(tokens) >= 2 else None
    allow = cfg.shell_allow
    if head1 in allow or (head2 and head2 in allow):
        return (True, "")
    return (False, f"'{head1}' not in allow-list")
