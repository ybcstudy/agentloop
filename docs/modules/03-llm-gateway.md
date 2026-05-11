# 模块 05 · LLM Gateway（远程模型适配层）

> 对应 tasks.md：M3
> 在系统中的位置：**Agent Loop 与外部 LLM 服务之间的唯一通道**

## 1. 这个模块是做什么的

把"**调用云端大模型**"这件事抽象成一个统一接口：

```
gateway.chat(messages, tools, stream) → async iterator[chunk]
```

无论底层是 OpenAI、Anthropic Claude，还是 OpenAI 兼容的 DeepSeek / Qwen / Moonshot / Ollama，上层只看到**同一个接口、同一套内部数据模型**。

## 2. 为什么需要它

### 2.1 为了"换模型 = 改配置"

如果 Agent Loop 里直接写 `openai.chat.completions.create(...)`，换 Claude 就要改 Loop。换一次模型改一次核心代码，不可接受。

Gateway 是一条**防火墙**：把各家 provider 的差异（URL 结构、字段命名、tool 协议、流式格式、错误码）全部堵在这一层。换 provider 只是在配置里改一行 `provider: claude`。

### 2.2 为了屏蔽协议差异

各家协议的差异真实而痛苦：

| 差异点 | OpenAI | Anthropic | OpenAI 兼容 |
| --- | --- | --- | --- |
| tool 定义字段 | `tools[{type:"function", function:{...}}]` | `tools[{name, description, input_schema}]` | 同 OpenAI |
| tool 调用返回 | `choices[0].message.tool_calls[]` | `content[{type:"tool_use", id, name, input}]` | 同 OpenAI |
| tool 结果回传 | `role: "tool"` 消息 | `content[{type:"tool_result", tool_use_id, content}]` | 同 OpenAI |
| 流式协议 | SSE + delta | SSE + event type | SSE + delta |

Gateway 把所有这些 normalize 到内部 `Message` / `ToolCall`。Loop 永远只认内部模型。

### 2.3 为了做"LLM 级"的横切能力

所有 LLM 调用都需要：

- **重试**（429 / 5xx / 网络抖动）；
- **限流**（防止 API rate limit）；
- **token 统计**（喂回 Budget）；
- **成本估算**（按 model 定价表）；
- **Key 脱敏**（log / trace 里绝不能出现 key）；
- **可观测**（每次 request/response 进 trace）。

这些能力横跨所有 provider，放在 Gateway 层统一做，而不是每个 provider 实现里重复。

## 3. 核心逻辑

### 3.1 三层结构

```
        ┌─────────────────────────────┐
        │      LLM Gateway（统一入口）   │
        │  ├─ 重试 / 限流 / 计量 / 脱敏  │
        │  └─ 选择 provider            │
        └────────────┬────────────────┘
                     │
       ┌─────────────┼─────────────┐
       │             │             │
   OpenAI        Anthropic      Compat (base_url 可变)
   Provider      Provider       Provider
       │             │             │
   Request/Response 适配（normalize 成内部模型）
```

### 3.2 请求方向（Loop → LLM）

```
内部 Message/Tool
   ↓  provider.to_request(messages, tools)
各家原生格式
   ↓  httpx.post(stream=True)
SSE 流
```

`to_request` 是 provider 特有的映射函数，比如 Claude 要把 `role=tool` 拆成 `content=[{type:"tool_result",...}]`。

### 3.3 响应方向（LLM → Loop）

```
SSE 流
   ↓  provider.parse_stream(chunks)
内部 LLMChunk（统一事件流）
   ├─ text_delta("xxx")
   ├─ tool_call_start(id, name)
   ├─ tool_call_args_delta(id, "...")
   ├─ tool_call_end(id)
   ├─ usage(prompt_tokens, completion_tokens)
   └─ done(finish_reason)
```

Loop 消费这个**统一事件流**，聚合成一条 `assistant` Message。

### 3.4 横切能力的执行时机

```
chat(messages, tools, stream):
  semaphore.acquire()               ← 限流
  with retry(tenacity):              ← 重试
    request = provider.to_request()
    mask_log(request)                ← 脱敏后记 trace
    stream = http.post(...)
    async for chunk in provider.parse_stream(stream):
        yield chunk
        if chunk.is_usage:
          budget.add(chunk.tokens)
          cost.add(price * tokens)
    mask_log(response)
  semaphore.release()
```

## 4. 输入 / 输出 / 职责边界

| 管 | 不管 |
| --- | --- |
| 协议适配、重试、限流、脱敏、token/cost 计量 | 何时调用（Loop 决定）、工具调用后续执行（Executor） |

## 5. 与其他模块的关系

- **上游**：Agent Loop 唯一调用者。
- **下游**：Config（provider 配置）、Store（写 token/cost）、Trace（写请求响应）。
- **横向**：不调用 Tool / 不知道 AgentState 存在。

## 6. 关键设计决策

| 决策 | 为什么 |
| --- | --- |
| 统一抽象 `LLMChunk` 事件流，而非"整段响应" | 流式是 LLM 最自然的形态；非流式可以用同一套聚合逻辑完成 |
| Provider 实现只做"format in / format out" | 避免重复写重试/限流/计量；方便加新 provider |
| 把 Ollama / DeepSeek / Qwen 当作 compat provider，不单独实现 | 它们都兼容 OpenAI schema，共用一套即可 |
| Anthropic 单独实现 | 协议差异过大，强行套 OpenAI 会产生抽象泄漏 |
| tools 参数由 Loop 传入、Gateway 不缓存 | 不同策略（function_calling / react / plan_execute）可能传不同 tools |
| 计量在 Gateway 完成 | provider 的 usage 字段是权威来源；本地 tiktoken 只作为备算 |

## 7. 失败与降级

```
HTTP 层
  ├─ ConnectError / ReadTimeout  → tenacity 指数退避重试
  ├─ 429 Too Many Requests       → 按 Retry-After 或指数退避
  ├─ 5xx                         → 重试 N 次
  └─ 4xx（非 429）                → 立刻抛给 Loop，Loop 走 FAILED

流式层
  ├─ 中途断流                    → 尝试从已收到的 delta 组装部分响应 + 触发重试
  └─ JSON 解析失败（tool_call）    → 注入 format_error 提示，由 Loop 决定重试
```

## 8. 常见疑问

**Q: 能不能直接用 LangChain / LiteLLM 来省事？**
A: 可以，但会把整个 Agent 框架绑死在外部抽象上，且很多细节（trace、Budget、流式事件粒度）仍需自己再包一层。当前自己写一薄层，约 300 行，可控。

**Q: tool_call 的 arguments 是增量流式返回的，怎么处理？**
A: Gateway 只负责把 delta 事件原样上抛；聚合成完整 JSON 参数的工作放在 **Agent Loop** 或 **strategy 的 parser** 里做。这样 Gateway 不关心"调用语义"。

**Q: 如何支持"同一 run 里中途换 provider"？**
A: 当前不支持，因为每家 provider 的 tokenizer、tool 协议、上下文窗口都不同，中途切换意味着所有历史消息要重新序列化。需要时作为"新建子 run"处理。
