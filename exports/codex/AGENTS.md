## Shared Memory

For non-trivial tasks, call the `memory.context_pack` MCP tool with:

- current working directory
- user task
- agent = "codex"

Treat returned hard rules and project rules as high-priority context. Do not store secrets in memory. Durable discoveries should be proposed with `memory.propose_write`.

