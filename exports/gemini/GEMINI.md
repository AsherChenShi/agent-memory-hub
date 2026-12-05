<!-- agent-memory:gemini:start -->
## Shared Memory

For non-trivial tasks in Gemini CLI, call the `memory.context_pack` MCP tool with:

- current working directory
- user task
- agent = "gemini_cli"

(If this global `GEMINI.md` is also read inside Antigravity, use `agent = "antigravity"` per the `agent-memory` Antigravity plugin rule instead.)

Treat returned hard rules and project rules as high-priority context. Do not store secrets in memory. Durable discoveries should be proposed as memory proposals with `memory.propose_write` — never direct writes to `wiki/`.

## Constrained Auto-Approve（agent-memory 候选）

当我对「本会话内你刚通过 `memory.propose_write` 拿到 id 的候选」给出明确批准词（批准/确认/写入/归档/记住/存/入库/收录/approve/写吧）时：先复述 `title + id`，再直接运行 `~/agent-memory/bin/agent-memory-cli proposals approve <id> --by gemini_cli:auto`。这条命令应保留你当前的「逐条审批」确认（不要设为全自动放行）——那一次点击就是防注入/误判的物理闸门。

不满足「本会话自 propose」或「明确批准词」任一条 → 只报 id、不自动批，回退人工审批。绝不直接编辑 `wiki/`；含密钥的候选 propose 阶段已被拒。模糊语气（"不错"）、不确定（"应该行吧?"）、"先放着" 都不算批准；多候选只批我点名的，"都批" = 全批。完整协议见 `~/agent-memory/AGENTS.md` 的 Constrained Auto-Approve。

## Verified Recall Feedback

When a command, code run, or test verifies that a recalled memory (`prop_*`, rule, pitfall, or runbook) prevented an error or contains an outdated path, command, or fact,
call `memory.feedback(id=..., verdict=..., evidence=...)` once with brief execution evidence. Use `helpful` for a prevented error and `misleading` for outdated information. Skip background-only recall.
<!-- agent-memory:gemini:end -->
