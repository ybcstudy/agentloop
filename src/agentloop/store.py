"""
M2 Store
=========
裸 sqlite3 实现：3 张表 runs / steps / messages。
不用 ORM 的理由：结构很简单、写入热路径、避免 SQLModel 启动慢。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Iterable, Optional

from agentloop.models import (
    Message,
    Run,
    Step,
    ToolCall,
    ToolResult,
    Usage,
)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    strategy TEXT NOT NULL,
    state TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    final_answer TEXT,
    error TEXT,
    usage_json TEXT NOT NULL,
    iteration INTEGER NOT NULL DEFAULT 0,
    parent_run_id TEXT
);

CREATE TABLE IF NOT EXISTS steps (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    state_before TEXT NOT NULL,
    state_after TEXT NOT NULL,
    thought TEXT,
    tool_calls_json TEXT NOT NULL,
    tool_results_json TEXT NOT NULL,
    usage_json TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    FOREIGN KEY(run_id) REFERENCES runs(id)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT,
    tool_calls_json TEXT,
    tool_result_json TEXT,
    created_at REAL NOT NULL,
    FOREIGN KEY(run_id) REFERENCES runs(id)
);

CREATE INDEX IF NOT EXISTS idx_steps_run ON steps(run_id, idx);
CREATE INDEX IF NOT EXISTS idx_msg_run ON messages(run_id, seq);
"""


class Store:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)

    # ---- run ----
    def save_run(self, run: Run) -> None:
        self._conn.execute(
            """INSERT OR REPLACE INTO runs
            (id, goal, strategy, state, started_at, ended_at, final_answer, error,
             usage_json, iteration, parent_run_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                run.id, run.goal, run.strategy, run.state.value,
                run.started_at, run.ended_at, run.final_answer, run.error,
                run.usage.model_dump_json(), run.iteration, run.parent_run_id,
            ),
        )

    def get_run(self, run_id: str) -> Optional[Run]:
        row = self._conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            return None
        return Run(
            id=row["id"], goal=row["goal"], strategy=row["strategy"],
            state=row["state"], started_at=row["started_at"],
            ended_at=row["ended_at"], final_answer=row["final_answer"],
            error=row["error"], usage=Usage.model_validate_json(row["usage_json"]),
            iteration=row["iteration"], parent_run_id=row["parent_run_id"],
        )

    def list_runs(self, limit: int = 50) -> list[Run]:
        rows = self._conn.execute(
            "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self.get_run(r["id"]) for r in rows]  # type: ignore

    # ---- step ----
    def save_step(self, step: Step) -> None:
        self._conn.execute(
            """INSERT OR REPLACE INTO steps
            (id, run_id, idx, state_before, state_after, thought,
             tool_calls_json, tool_results_json, usage_json, started_at, ended_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                step.id, step.run_id, step.index,
                step.state_before.value, step.state_after.value, step.thought,
                json.dumps([tc.model_dump() for tc in step.tool_calls], ensure_ascii=False),
                json.dumps([tr.model_dump() for tr in step.tool_results], ensure_ascii=False),
                step.usage.model_dump_json(),
                step.started_at, step.ended_at,
            ),
        )

    def steps_of(self, run_id: str) -> list[Step]:
        rows = self._conn.execute(
            "SELECT * FROM steps WHERE run_id=? ORDER BY idx", (run_id,)
        ).fetchall()
        return [
            Step(
                id=r["id"], run_id=r["run_id"], index=r["idx"],
                state_before=r["state_before"], state_after=r["state_after"],
                thought=r["thought"],
                tool_calls=[ToolCall(**x) for x in json.loads(r["tool_calls_json"])],
                tool_results=[ToolResult(**x) for x in json.loads(r["tool_results_json"])],
                usage=Usage.model_validate_json(r["usage_json"]),
                started_at=r["started_at"], ended_at=r["ended_at"],
            )
            for r in rows
        ]

    # ---- messages ----
    def append_message(self, run_id: str, seq: int, msg: Message) -> None:
        self._conn.execute(
            """INSERT INTO messages
            (run_id, seq, role, content, tool_calls_json, tool_result_json, created_at)
            VALUES (?,?,?,?,?,?,?)""",
            (
                run_id, seq, msg.role, msg.content,
                json.dumps([tc.model_dump() for tc in msg.tool_calls], ensure_ascii=False)
                if msg.tool_calls else None,
                msg.tool_result.model_dump_json() if msg.tool_result else None,
                msg.created_at,
            ),
        )

    def messages_of(self, run_id: str) -> list[Message]:
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE run_id=? ORDER BY seq", (run_id,)
        ).fetchall()
        out: list[Message] = []
        for r in rows:
            tcs = [ToolCall(**x) for x in json.loads(r["tool_calls_json"])] if r["tool_calls_json"] else []
            tr = ToolResult.model_validate_json(r["tool_result_json"]) if r["tool_result_json"] else None
            out.append(Message(
                role=r["role"], content=r["content"],
                tool_calls=tcs, tool_result=tr,
                created_at=r["created_at"],
            ))
        return out

    def close(self) -> None:
        self._conn.close()
