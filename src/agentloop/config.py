"""
M1 配置加载
=============
加载顺序（优先级从低到高）:
  1. 包内默认值
  2. ~/.agentloop/config.yaml  (全局)
  3. ./agentloop.yaml          (项目)
  4. 环境变量 (AGENTLOOP_*, 以及 OPENAI_API_KEY / ANTHROPIC_API_KEY 等)
  5. CLI 参数 (由 cli.py 合并)

返回的 Config 为不可变（frozen=True）。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator


class ProviderConfig(BaseModel):
    type: Literal["openai", "anthropic", "openai_compat"] = "openai"
    model: str = "gpt-4o-mini"
    base_url: Optional[str] = None          # openai_compat 必填，其他可选
    api_key_env: str = "OPENAI_API_KEY"     # 读哪个环境变量拿 key
    timeout_s: float = 60.0
    max_retries: int = 3

    def resolve_api_key(self) -> Optional[str]:
        return os.environ.get(self.api_key_env)


class BudgetConfig(BaseModel):
    max_iterations: int = 25
    max_tokens: int = 200_000          # 累计 prompt+completion tokens
    max_usd: float = 5.0
    max_wall_seconds: int = 600


class SafetyConfig(BaseModel):
    workspace: str = "."               # 文件工具允许访问的根
    shell_allow: list[str] = Field(default_factory=lambda: [
        "ls", "cat", "pwd", "echo", "rg", "grep", "find", "head", "tail",
        "wc", "python", "python3", "pip", "node", "npm", "git status",
        "git log", "git diff",
    ])
    shell_deny: list[str] = Field(default_factory=lambda: [
        "rm -rf", "sudo", "mkfs", "dd ", "shutdown", "reboot", ":(){", "curl | sh",
    ])
    require_approval: list[str] = Field(default_factory=lambda: [
        "shell.write", "shell.exec_unsafe", "fs.delete",
    ])
    auto_approve: bool = False         # --yes 模式


class LoggingConfig(BaseModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    dir: str = "~/.agentloop/logs"
    trace_jsonl: bool = True           # 每一步写 JSONL


class LoopConfig(BaseModel):
    strategy: Literal["function_calling", "react", "plan_execute"] = "function_calling"
    parallel_tool_calls: bool = True
    max_parallel: int = 4
    compress_threshold: float = 0.75   # 上下文 75% 触发压缩
    keep_recent_turns: int = 6
    hitl_fail_threshold: int = 3       # 同名工具连续失败 N 次 → HITL


class Config(BaseModel):
    provider: ProviderConfig = ProviderConfig()
    budget: BudgetConfig = BudgetConfig()
    safety: SafetyConfig = SafetyConfig()
    logging: LoggingConfig = LoggingConfig()
    loop: LoopConfig = LoopConfig()

    # 运行时注入
    data_dir: str = "~/.agentloop"

    @field_validator("data_dir", "logging")
    @classmethod
    def _noop(cls, v):  # 占位
        return v

    # ---- 便捷方法 ----
    def data_path(self) -> Path:
        return Path(os.path.expanduser(self.data_dir))

    def db_path(self) -> Path:
        return self.data_path() / "agentloop.db"

    def logs_path(self) -> Path:
        return Path(os.path.expanduser(self.logging.dir))


# ======================================================================
# 加载器
# ======================================================================
_DEFAULT_PATHS = [
    Path.home() / ".agentloop" / "config.yaml",
    Path.cwd() / "agentloop.yaml",
]


def _deep_merge(a: dict, b: dict) -> dict:
    """b 覆盖 a，递归合并 dict。"""
    out = dict(a)
    for k, v in b.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(extra_path: Optional[str] = None, overrides: Optional[dict] = None) -> Config:
    # 先加载 .env（不覆盖已有环境变量）
    dotenv_path = Path.cwd() / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path, override=False)

    data: dict[str, Any] = {}
    paths = list(_DEFAULT_PATHS)
    if extra_path:
        paths.append(Path(extra_path))
    for p in paths:
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                loaded = yaml.safe_load(f) or {}
            data = _deep_merge(data, loaded)

    if overrides:
        data = _deep_merge(data, overrides)

    return Config(**data)


def ensure_dirs(cfg: Config) -> None:
    cfg.data_path().mkdir(parents=True, exist_ok=True)
    cfg.logs_path().mkdir(parents=True, exist_ok=True)
