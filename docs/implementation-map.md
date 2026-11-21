# Implementation map

This is the community framework. Installation state, schedules and user data
belong to each user's local vault; they are not inherited from the maintainer.

| Capability | Implementation |
|---|---|
| MCP search, get, context_pack, answer, capture, propose | `bin/agent-memory-mcp` |
| Policy-filtered event search/read | `scripts/memory_episodes.py` |
| Isolated Dreaming snapshots and plan validation | `scripts/memory_dream.py` |
| Native Codex task next/read/submit | `scripts/memory_native_task.py` |
| API and local inference adapters | `scripts/memory_inference.py` |
| Reviewed corrections, locking and recovery | `scripts/memory_changes.py` |
| Incremental jobs and inactive launchd generation | `scripts/memory_schedule.py` |
| Derived topic navigation | `scripts/memory_views.py` |
| Managed client startup blocks | `scripts/memory_startup.py` |
| CLI approvals, secret references, checkpoints | `bin/agent-memory-cli` |
| Telegram/Feishu entry points | `bin/agent-memory-message-gateway` |
| Local privacy boundary for public releases | `scripts/check_public_release.py` |
| Full program acceptance | `scripts/validate_upgrade.py`, `tests/`, `scripts/phase*_check.rb` |

See [evidence and Dreaming](local-memory-upgrade.md), [command usage](usage.md),
[public distribution](public-distribution.md), and [roadmap](../ROADMAP.md).
Program checks establish behavior and boundaries, not real-task memory quality.
