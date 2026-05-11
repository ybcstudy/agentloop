"""
M8 CLI
=======
Typer 入口。命令：
- alp run "目标"         运行一次 Agent
- alp resume <run_id>    （M6 之后）恢复暂停的 run
- alp history            查看历史 run
- alp ls-tools           列出所有已注册工具
- alp spec <subcmd>      Spec 开发模式
- alp doctor             检查环境（API key / 可达性）
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from agentloop import __version__
from agentloop.config import Config, ensure_dirs, load_config
from agentloop.llm.gateway import LLMGateway
from agentloop.logging_setup import setup_logging
from agentloop.loop.runner import AgentRunner
from agentloop.models import RunRequest
from agentloop.security.approval import AutoApprover, ConsoleApprover
from agentloop.security.sandbox import configure as configure_sandbox
from agentloop.store import Store
from agentloop.trace import Trace

# 触发内置工具注册
import agentloop.tools.builtin  # noqa: F401
from agentloop.tools.registry import default_registry


app = typer.Typer(
    name="agentloop",
    help="本地 Agent 执行循环（远程 LLM，本地工具/状态）",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


def _bootstrap(config_path: Optional[str] = None, workspace: Optional[str] = None) -> Config:
    cfg = load_config(extra_path=config_path)
    ensure_dirs(cfg)
    setup_logging(cfg)
    configure_sandbox(cfg.safety, workspace=workspace)
    return cfg


# ======================================================================
# version / doctor
# ======================================================================
@app.command()
def version() -> None:
    """显示版本。"""
    console.print(f"agentloop [cyan]{__version__}[/cyan]")


@app.command()
def doctor(
    config: Optional[str] = typer.Option(None, "--config", "-c"),
) -> None:
    """检查配置与环境变量。"""
    cfg = _bootstrap(config)
    key = cfg.provider.resolve_api_key()
    table = Table(title="agentloop doctor")
    table.add_column("item"); table.add_column("value")
    table.add_row("provider", cfg.provider.type)
    table.add_row("model", cfg.provider.model)
    table.add_row("api_key_env", cfg.provider.api_key_env)
    table.add_row("api_key_set", "[green]yes[/green]" if key else "[red]NO[/red]")
    table.add_row("base_url", cfg.provider.base_url or "(default)")
    table.add_row("workspace", str(Path(cfg.safety.workspace).resolve()))
    table.add_row("data_dir", str(cfg.data_path()))
    table.add_row("tools_registered", str(len(default_registry.list_names())))
    console.print(table)
    if not key:
        console.print(f"\n[yellow]请设置环境变量 {cfg.provider.api_key_env} "
                      f"或创建 .env 文件[/yellow]")


# ======================================================================
# ls-tools
# ======================================================================
@app.command("ls-tools")
def ls_tools(
    config: Optional[str] = typer.Option(None, "--config", "-c"),
) -> None:
    """列出已注册工具。"""
    _bootstrap(config)
    table = Table(title="registered tools")
    table.add_column("name"); table.add_column("side"); table.add_column("approval"); table.add_column("description")
    for name in default_registry.list_names():
        e = default_registry.get(name)
        if not e:
            continue
        table.add_row(
            e.schema.name,
            e.schema.side_effect,
            "[yellow]yes[/yellow]" if e.schema.requires_approval else "no",
            (e.schema.description or "").splitlines()[0][:80],
        )
    console.print(table)


# ======================================================================
# run
# ======================================================================
@app.command()
def run(
    goal: str = typer.Argument(..., help="任务描述"),
    strategy: Optional[str] = typer.Option(None, "--strategy", "-s",
                                           help="function_calling|react|plan_execute"),
    max_iter: Optional[int] = typer.Option(None, "--max-iter"),
    tools: Optional[str] = typer.Option(None, "--tools", help="逗号分隔的工具白名单"),
    yes: bool = typer.Option(False, "--yes", "-y", help="跳过所有审批"),
    workspace: Optional[str] = typer.Option(None, "--workspace", "-w"),
    config: Optional[str] = typer.Option(None, "--config", "-c"),
) -> None:
    """运行一次 Agent。"""
    cfg = _bootstrap(config, workspace)
    if yes:
        cfg.safety.auto_approve = True
    if not cfg.provider.resolve_api_key():
        console.print(f"[red]错误[/red]: 未设置 {cfg.provider.api_key_env}。"
                      f"先 `alp doctor` 或填写 .env。")
        raise typer.Exit(code=2)

    store = Store(cfg.db_path())
    trace = Trace(cfg.logs_path() / "trace.jsonl")
    gateway = LLMGateway(cfg)
    approver = AutoApprover() if cfg.safety.auto_approve else ConsoleApprover()
    runner = AgentRunner(cfg, gateway, default_registry, store, trace, approver)

    req = RunRequest(
        goal=goal, strategy=strategy,
        max_iterations=max_iter,
        tools=[t.strip() for t in tools.split(",")] if tools else None,
    )

    console.print(f"[dim]run: {goal}[/dim]")
    result = asyncio.run(runner.run(req))

    console.print()
    if result.final_answer:
        console.print(Markdown(result.final_answer))
    console.print(
        f"\n[dim]state={result.state.value} "
        f"iter={result.iteration} "
        f"tokens={result.usage.total_tokens} "
        f"cost=${result.usage.cost_usd:.4f}[/dim]"
    )
    if result.error:
        console.print(f"[red]{result.error}[/red]")
    console.print(f"[dim]run_id={result.id}[/dim]")
    trace.close()
    store.close()


# ======================================================================
# history
# ======================================================================
@app.command()
def history(
    limit: int = typer.Option(20, "--limit", "-n"),
    config: Optional[str] = typer.Option(None, "--config", "-c"),
) -> None:
    """列出历史 run。"""
    cfg = _bootstrap(config)
    store = Store(cfg.db_path())
    runs = store.list_runs(limit=limit)
    table = Table(title=f"recent runs ({len(runs)})")
    for c in ("id", "state", "iter", "tokens", "cost", "goal"):
        table.add_column(c)
    for r in runs:
        table.add_row(
            r.id, r.state.value, str(r.iteration),
            str(r.usage.total_tokens), f"${r.usage.cost_usd:.4f}",
            (r.goal or "")[:60],
        )
    console.print(table)
    store.close()


# ======================================================================
# show
# ======================================================================
@app.command()
def show(
    run_id: str = typer.Argument(...),
    config: Optional[str] = typer.Option(None, "--config", "-c"),
) -> None:
    """查看某个 run 的步骤。"""
    cfg = _bootstrap(config)
    store = Store(cfg.db_path())
    r = store.get_run(run_id)
    if not r:
        console.print(f"[red]run not found[/red]: {run_id}")
        raise typer.Exit(code=1)
    console.print(f"[bold]{r.id}[/bold]  {r.state.value}  iter={r.iteration}  "
                  f"tokens={r.usage.total_tokens}  cost=${r.usage.cost_usd:.4f}")
    console.print(f"[dim]goal:[/dim] {r.goal}")
    for s in store.steps_of(run_id):
        console.print(f"\n[cyan]step {s.index}[/cyan]  {s.state_before.value}→{s.state_after.value}")
        if s.thought:
            console.print(f"  [dim]thought:[/dim] {s.thought[:200]}")
        for tc in s.tool_calls:
            console.print(f"  [yellow]→[/yellow] {tc.name}({tc.arguments})")
        for tr in s.tool_results:
            mark = "[green]✓[/green]" if tr.ok else "[red]✗[/red]"
            console.print(f"  {mark} {tr.name}: {(tr.content or tr.error or '')[:200]}")
    if r.final_answer:
        console.print("\n[bold]final answer:[/bold]")
        console.print(Markdown(r.final_answer))
    store.close()


# ======================================================================
# spec
# ======================================================================
spec_app = typer.Typer(help="Spec 开发模式：requirements → design → tasks → code")
app.add_typer(spec_app, name="spec")


@spec_app.command("req")
def spec_req(
    topic: str = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", "-y"),
    config: Optional[str] = typer.Option(None, "--config", "-c"),
) -> None:
    """生成 docs/spec/requirements.md。"""
    from agentloop.spec.mode import run_spec_stage
    cfg = _bootstrap(config)
    if yes:
        cfg.safety.auto_approve = True
    asyncio.run(run_spec_stage(cfg, stage="requirements", topic=topic))


@spec_app.command("design")
def spec_design(
    yes: bool = typer.Option(False, "--yes", "-y"),
    config: Optional[str] = typer.Option(None, "--config", "-c"),
) -> None:
    """根据 requirements.md 生成 design.md。"""
    from agentloop.spec.mode import run_spec_stage
    cfg = _bootstrap(config)
    if yes:
        cfg.safety.auto_approve = True
    asyncio.run(run_spec_stage(cfg, stage="design"))


@spec_app.command("tasks")
def spec_tasks(
    yes: bool = typer.Option(False, "--yes", "-y"),
    config: Optional[str] = typer.Option(None, "--config", "-c"),
) -> None:
    """根据 design.md 生成 tasks.md。"""
    from agentloop.spec.mode import run_spec_stage
    cfg = _bootstrap(config)
    if yes:
        cfg.safety.auto_approve = True
    asyncio.run(run_spec_stage(cfg, stage="tasks"))


if __name__ == "__main__":
    app()
