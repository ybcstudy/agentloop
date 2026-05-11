"""
M1 日志
========
- 控制台：Rich 彩色
- 文件：~/.agentloop/logs/agentloop.log 轮转
- 走 loguru，统一模块都用 `from loguru import logger`
"""
from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger

from agentloop.config import Config


_configured = False


def setup_logging(cfg: Config) -> None:
    global _configured
    if _configured:
        return
    _configured = True

    logger.remove()
    # 控制台
    logger.add(
        sys.stderr,
        level=cfg.logging.level,
        colorize=True,
        format="<green>{time:HH:mm:ss}</green> <level>{level:<7}</level> "
               "<cyan>{name}:{line}</cyan> {message}",
    )
    # 文件
    log_dir = cfg.logs_path()
    log_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        log_dir / "agentloop.log",
        level=cfg.logging.level,
        rotation="10 MB",
        retention="7 days",
        enqueue=True,
        encoding="utf-8",
    )


__all__ = ["setup_logging", "logger"]
