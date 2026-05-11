"""
M6 ★ Agent Runner：执行循环核心
================================
状态机主循环。策略负责"这一步想什么/怎么问 LLM/怎么解释返回"，
Runner 负责"状态切换、审批、执行工具、落盘、预算、中断、压缩"。

伪代码视角：
    loop:
        IDLE → THINKING: 策略决定下一个 assistant 消息（可能含 tool_calls）
        THINKING → if tool_calls:
                      → AWAITING_APPROVAL (若有 requires_approval)
                      → ACTING (并发执行)
                      → OBSERVING (把结果写回消息)
                      → 回到 THINKING
                   else:
                      → 模型自然语言回答 → DONE
        每轮后：check budget / compress if needed / check interrupt
"""
from __future__ import annotations

import asyncio
import signal
import time
from collections import defaultdict
from typing import Optional

from loguru import logger

from agentloop.config import Config
from agentloop.llm.gateway import LLMGateway
from agentloop.loop.budget import Budget, BudgetExceeded
from agentloop.loop.context import ContextManager
from agentloop.models import (
    LoopState, Message, Run, RunRequest, Step, ToolCall, ToolResult, Usage,
)
from agentloop.security.approval import Approver
from agentloop.store import Store
from agentloop.tools.executor import ToolExecutor
from agentloop.tools.registry import Registry
from agentloop.trace import Trace


class AgentRunner:
    def __init__(
        self,
        cfg: Config,
        gateway: LLMGateway,
        registry: Registry,
        store: Store,
        trace: Trace,
        approver: Approver,
    ):
        self.cfg = cfg
        self.gateway = gateway
        self.registry = registry
        self.store = store
        self.trace = trace
        self.approver = approver
        self.executor = ToolExecutor(
            registry,
            max_parallel=cfg.loop.max_parallel,
        )
        self._interrupted = False
        self._orig_sigint = None

    # -----------------------------------------------------------
    # 主入口
    # -----------------------------------------------------------
    async def run(self, request: RunRequest) -> Run:
        strategy_name = request.strategy or self.cfg.loop.strategy
        from agentloop.strategies import get_strategy
        strategy = get_strategy(strategy_name)

        run = Run(
            goal=request.goal,
            strategy=strategy_name,
            state=LoopState.IDLE,
            parent_run_id=request.parent_run_id,
        )
        self.store.save_run(run)
        self.trace.emit("run.start", run_id=run.id, goal=run.goal, strategy=strategy_name)

        # 上下文
        ctx = ContextManager(
            self.cfg.loop,
            context_window=self.gateway.context_window(),
            token_counter=self.gateway.count_tokens,
        )
        system_prompt = request.system_prompt or strategy.default_system_prompt()
        ctx.set_system(system_prompt)
        ctx.add(Message(role="user", content=request.goal))
        self.store.append_message(run.id, 0, ctx.messages[0])
        self.store.append_message(run.id, 1, ctx.messages[1])

        budget_cfg = self.cfg.budget.model_copy()
        if request.max_iterations:
            budget_cfg.max_iterations = request.max_iterations
        budget = Budget.new(budget_cfg)

        # 可用工具
        tools = self.registry.all_schemas(request.tools)

        # 注册 SIGINT
        self._install_sigint()

        try:
            while True:
                budget.tick_iteration()
                budget.check_wall()

                # ---- THINKING ----
                self._set_state(run, LoopState.THINKING)
                self.trace.emit("think.begin", run_id=run.id, iter=budget.iteration)

                step = Step(
                    run_id=run.id, index=budget.iteration,
                    state_before=LoopState.THINKING, state_after=LoopState.THINKING,
                )

                resp = await self.gateway.chat(
                    ctx.messages, tools,
                    parallel_tool_calls=self.cfg.loop.parallel_tool_calls,
                )
                budget.add_usage(resp.usage)
                step.usage = resp.usage
                step.thought = resp.message.content
                assistant_msg = resp.message
                ctx.add(assistant_msg)
                self.store.append_message(run.id, len(ctx.messages) - 1, assistant_msg)
                self.trace.emit(
                    "think.end", run_id=run.id, iter=budget.iteration,
                    tokens=resp.usage.total_tokens, cost=resp.usage.cost_usd,
                    tool_calls=[tc.name for tc in assistant_msg.tool_calls],
                    finish=resp.finish_reason,
                )

                # ---- 无工具调用 = 终止 ----
                if not assistant_msg.tool_calls:
                    run.final_answer = assistant_msg.content or ""
                    self._set_state(run, LoopState.DONE)
                    step.state_after = LoopState.DONE
                    self.store.save_step(step)
                    break

                step.tool_calls = list(assistant_msg.tool_calls)

                # ---- AWAITING_APPROVAL ----
                need_approve = self._need_approval(assistant_msg.tool_calls)
                if need_approve:
                    self._set_state(run, LoopState.AWAITING_APPROVAL)
                    self.trace.emit("approval.begin", run_id=run.id,
                                    calls=[tc.name for tc in need_approve])
                    denied, quit_ = await self._ask_approval(need_approve)
                    if quit_:
                        run.error = "user quit at approval"
                        self._set_state(run, LoopState.FAILED)
                        step.state_after = LoopState.FAILED
                        self.store.save_step(step)
                        break
                    # 对于被拒的，插一条伪造的 ToolResult（告诉 LLM 用户拒绝了）
                    if denied:
                        denied_ids = {c.id for c in denied}
                        remaining = [c for c in assistant_msg.tool_calls if c.id not in denied_ids]
                        denied_results = [
                            ToolResult(tool_call_id=c.id, name=c.name, ok=False,
                                       error="user denied this tool call")
                            for c in denied
                        ]
                        assistant_msg.tool_calls = remaining  # 剩下的继续执行
                        for r in denied_results:
                            m = Message(role="tool", tool_result=r)
                            ctx.add(m)
                            self.store.append_message(run.id, len(ctx.messages) - 1, m)
                            step.tool_results.append(r)

                # ---- ACTING ----
                if assistant_msg.tool_calls:
                    self._set_state(run, LoopState.ACTING)
                    self.trace.emit("act.begin", run_id=run.id,
                                    calls=[tc.name for tc in assistant_msg.tool_calls])

                    # 检测 final_answer 直接短路
                    fa = next((c for c in assistant_msg.tool_calls if c.name == "final_answer"), None)
                    if fa:
                        run.final_answer = str(fa.arguments.get("answer", ""))
                        tr = ToolResult(
                            tool_call_id=fa.id, name="final_answer", ok=True,
                            content=run.final_answer,
                        )
                        m = Message(role="tool", tool_result=tr)
                        ctx.add(m)
                        self.store.append_message(run.id, len(ctx.messages) - 1, m)
                        step.tool_results.append(tr)
                        self._set_state(run, LoopState.DONE)
                        step.state_after = LoopState.DONE
                        self.store.save_step(step)
                        break

                    results = await self.executor.run_many(assistant_msg.tool_calls)

                    # ---- OBSERVING ----
                    self._set_state(run, LoopState.OBSERVING)
                    for r in results:
                        m = Message(role="tool", tool_result=r)
                        ctx.add(m)
                        self.store.append_message(run.id, len(ctx.messages) - 1, m)
                        step.tool_results.append(r)
                    self.trace.emit(
                        "observe", run_id=run.id,
                        ok=[r.ok for r in results], names=[r.name for r in results],
                    )

                    # HITL: 同名连续失败超阈值
                    if self._should_hitl(run.id, results):
                        run.error = "tool repeatedly failed, escalating to HITL"
                        self._set_state(run, LoopState.HITL)
                        step.state_after = LoopState.HITL
                        self.store.save_step(step)
                        break

                # 记录一轮
                run.iteration = budget.iteration
                step.ended_at = time.time()
                step.state_after = run.state
                self.store.save_step(step)
                run.usage.add(resp.usage)
                self.store.save_run(run)

                # ---- COMPRESSING ----
                if ctx.need_compress():
                    self._set_state(run, LoopState.COMPRESSING)
                    self.trace.emit("compress.begin", run_id=run.id,
                                    msgs=len(ctx.messages))
                    await ctx.compress(self._summarize)
                    self.trace.emit("compress.end", run_id=run.id,
                                    msgs=len(ctx.messages))

                # ---- 中断 ----
                if self._interrupted:
                    self._set_state(run, LoopState.PAUSED)
                    self.trace.emit("pause", run_id=run.id)
                    break

        except BudgetExceeded as e:
            run.error = f"budget exceeded: {e}"
            self._set_state(run, LoopState.FAILED)
            self.trace.emit("budget.exceeded", run_id=run.id, reason=str(e))
        except Exception as e:
            logger.exception("loop crashed")
            run.error = f"{type(e).__name__}: {e}"
            self._set_state(run, LoopState.FAILED)
            self.trace.emit("loop.error", run_id=run.id, err=str(e))
        finally:
            self._restore_sigint()
            run.ended_at = time.time()
            self.store.save_run(run)
            self.trace.emit(
                "run.end", run_id=run.id, state=run.state.value,
                iterations=run.iteration, tokens=run.usage.total_tokens,
                cost=run.usage.cost_usd,
            )

        return run

    # -----------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------
    def _set_state(self, run: Run, s: LoopState) -> None:
        run.state = s
        self.store.save_run(run)

    def _need_approval(self, calls: list[ToolCall]) -> list[ToolCall]:
        if self.cfg.safety.auto_approve:
            return []
        out: list[ToolCall] = []
        for c in calls:
            entry = self.registry.get(c.name)
            if entry and (entry.schema.requires_approval or c.name in self.cfg.safety.require_approval):
                out.append(c)
        return out

    async def _ask_approval(self, calls: list[ToolCall]) -> tuple[list[ToolCall], bool]:
        """返回 (被拒的, 是否 quit)。"""
        denied: list[ToolCall] = []
        for c in calls:
            d = await self.approver.approve(c)
            if d == "quit":
                return (denied, True)
            if d == "deny":
                denied.append(c)
            # approve / approve_all 都视为允许
        return (denied, False)

    def _should_hitl(self, run_id: str, results: list[ToolResult]) -> bool:
        """同名工具连续失败 ≥ 阈值。"""
        threshold = self.cfg.loop.hitl_fail_threshold
        steps = self.store.steps_of(run_id)
        recent_failures: dict[str, int] = defaultdict(int)
        # 扫描最近 N 步（N = threshold）里每个工具名连续失败次数
        for step in steps[-(threshold - 1):] if threshold > 1 else []:
            for r in step.tool_results:
                if not r.ok:
                    recent_failures[r.name] += 1
        for r in results:
            if not r.ok:
                recent_failures[r.name] += 1
                if recent_failures[r.name] >= threshold:
                    return True
        return False

    async def _summarize(self, msgs: list[Message]) -> str:
        """用同一个 gateway 把一段消息压成三段式摘要。"""
        prompt = Message(
            role="system",
            content=(
                "你是上下文压缩助手。把下面的对话浓缩为三段式摘要：\n"
                "1. 已确认的事实（数据/发现）\n"
                "2. 已尝试过的路径 + 结果\n"
                "3. 下一步建议\n"
                "简洁，严禁编造。"
            ),
        )
        user = Message(
            role="user",
            content="\n\n".join(
                f"[{m.role}] {m.content or ''}"[:2000]
                for m in msgs if m.content
            ),
        )
        resp = await self.gateway.chat([prompt, user], temperature=0.0)
        return resp.message.content or "[empty summary]"

    # ---- SIGINT ----
    def _install_sigint(self) -> None:
        def handler(signum, frame):
            if self._interrupted:
                # 二次 Ctrl-C：硬退
                raise KeyboardInterrupt()
            logger.warning("SIGINT received: will pause after current step")
            self._interrupted = True

        try:
            self._orig_sigint = signal.signal(signal.SIGINT, handler)
        except (ValueError, OSError):
            # 非主线程无法注册
            pass

    def _restore_sigint(self) -> None:
        try:
            if self._orig_sigint is not None:
                signal.signal(signal.SIGINT, self._orig_sigint)
        except (ValueError, OSError):
            pass
