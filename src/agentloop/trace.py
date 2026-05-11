"""
M2 Trace
=========
追加式 JSONL。一行一个事件，不依赖 schema 演化。
Store 是结构化查询用，Trace 是时间线回放用。二者互补。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class Trace:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._fp = open(path, "a", encoding="utf-8", buffering=1)  # 行缓冲

    def emit(self, event: str, **fields: Any) -> None:
        row = {"ts": time.time(), "event": event, **fields}
        self._fp.write(json.dumps(row, ensure_ascii=False) + "\n")

    def close(self) -> None:
        try:
            self._fp.close()
        except Exception:
            pass
