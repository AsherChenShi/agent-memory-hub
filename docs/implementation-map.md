# Implementation map

This is the community framework. Installation state, schedules and user data
belong to each user's local vault; they are not inherited from the maintainer.

| Capability | Implementation |
|---|---|
| Public MCP server (29 tools over stdio) | `bin/agent-memory-mcp` |
| Clean Core indexing and packing | `scripts/memory_lexicon.py`, `scripts/memory_projection.py`, `scripts/memory_v11.py` |
| [Workspace registration](usage.md#workspace-registration) and process binding | `scripts/memory_projects.py`, `scripts/memory_workspace.py` |
| Chinese governance console | `scripts/memory_web.py`, `web/app.js`, `web/review.js`, `web/graph-space.js` |
| Policy-filtered event search/read and WorkBuddy session normalization/import | `scripts/memory_episodes.py` |
| Expiring Workboard notes and recipient-bound delivery receipts | `scripts/memory_workboard.py`, `scripts/memory_handoff.py`, `reports/workboard/` |
| Isolated Dreaming snapshots and plan validation | `scripts/memory_dream.py` |
| Native Codex task next/read/submit | `scripts/memory_native_task.py` |
| API and local inference adapters | `scripts/memory_inference.py` |
| Reviewed corrections, locking and recovery | `scripts/memory_changes.py` |
| Incremental jobs and inactive launchd generation | `scripts/memory_schedule.py` |
| Derived topic navigation | `scripts/memory_views.py` |
| Managed startup, init and doctor for coding clients | `scripts/memory_startup.py`, `scripts/memory_init.py`, `scripts/doctor.sh` |
| WorkBuddy and WorkBuddy AI rules, skill, bound MCP and prompt recall | `docs/startup/workbuddy*.md`, `exports/workbuddy/AGENTS.md`, `scripts/hooks/workbuddy_auto_recall.py` |
| CLI approvals, secret references, checkpoints | `bin/agent-memory-cli` |
| Telegram, Feishu and WeChat ClawBot capture | `bin/agent-memory-message-gateway`, `gateway/openclaw-wechat/`, [IM implementation](im-gateway-implementation.md) |
| Local privacy boundary for public releases | `scripts/check_public_release.py` |
| Full program acceptance (276 Python tests, Node suites, seven Ruby phases) | `scripts/validate_upgrade.py`, `tests/`, `scripts/phase*_check.rb` |

See [evidence and Dreaming](local-memory-upgrade.md), [command usage](usage.md),
[public distribution](public-distribution.md), and [roadmap](../ROADMAP.md).
Program checks establish behavior and boundaries, not real-task memory quality.
