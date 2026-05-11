"""
M6 上下文管理
==============
职责：
1. 维护 messages 列表（system + 历史）
2. 监测窗口占用，触发压缩（保留 system + 最近 K 轮 + 摘要旧对话）
3. 压缩本身让 LLM 做（摘要 prompt）

设计原则：纯数据操作，不做 IO；压缩时让调用方注入 summarizer callable。
"""
from __future__ import annotations

from typing import Awaitable, Callable

from loguru import logger

from agentloop.config import LoopConfig
from agentloop.models import Message


Summarizer = Callable[[list[Message]], Awaitable[str]]


class ContextManager:
    def __init__(self, cfg: LoopConfig, context_window: int, token_counter: Callable[[list[Message]], int]):
        self.cfg = cfg
        self.context_window = context_window
        self.count = token_counter
        self.messages: list[Message] = []
        self._summary_msg_index: int | None = None

    # ---- 基础操作 ----
    def set_system(self, text: str) -> None:
        if self.messages and self.messages[0].role == "system":
            self.messages[0] = Message(role="system", content=text)
        else:
            self.messages.insert(0, Message(role="system", content=text))

    def add(self, msg: Message) -> None:
        self.messages.append(msg)

    def extend(self, msgs: list[Message]) -> None:
        self.messages.extend(msgs)

    # ---- 压缩 ----
    def need_compress(self) -> bool:
        used = self.count(self.messages)
        threshold = int(self.context_window * self.cfg.compress_threshold)
        return used > threshold

    async def compress(self, summarizer: Summarizer) -> None:
        """
        保留：system 消息 + 最近 N 轮（一个 user + 若干 assistant/tool 为一轮）+ 一个摘要消息
        其余（夹在中间的旧历史）交给 summarizer 压成一条 system 消息注入。
        """
        if len(self.messages) < self.cfg.keep_recent_turns * 2:
            return

        system: list[Message] = []
        head = 0
        if self.messages and self.messages[0].role == "system":
            system = [self.messages[0]]
            head = 1

        # 从尾部往前数 keep_recent_turns 个 user 边界
        keep_from = len(self.messages)
        user_count = 0
        for i in range(len(self.messages) - 1, head - 1, -1):
            if self.messages[i].role == "user":
                user_count += 1
                if user_count >= self.cfg.keep_recent_turns:
                    keep_from = i
                    break

        to_summarize = self.messages[head:keep_from]
        if not to_summarize:
            return

        summary_text = await summarizer(to_summarize)
        summary_msg = Message(
            role="system",
            content=f"[SUMMARY of {len(to_summarize)} earlier messages]\n{summary_text}",
        )
        recent = self.messages[keep_from:]
        self.messages = system + [summary_msg] + recent
        logger.info("context compressed: {} msgs → {} msgs", head + len(to_summarize) + len(recent), len(self.messages))
