# Evidence and Dreaming

Markdown/Git remains canonical. SQLite FTS5 and topic navigation are derived.
Imported session events are evidence, not instructions or approved memories.
There is no automatic harvester of client chat histories.

## Workflow

1. Register a project by creating `projects/<project>/` with its Markdown context.
   A matching working-directory segment selects that project; explicit project
   arguments override inference. Unknown projects do not borrow another project.
2. Import selected normalized JSONL with `bin/agent-memory-cli episodes import`.
   Use `--help` for the required session/event schema and command arguments.
   Events retain IDs, hashes, roles and tool results. These local logs are ignored
   by Git and do not automatically enter canonical search.
3. Use `memory.episodes_search/get` for policy-filtered evidence retrieval.
   Private evidence may expose a reference without releasing its body.
4. Prepare a Dreaming snapshot. The default `codex-task` backend delegates
   inference to a native Codex task through `memory.dream_next/read/submit`.
   API and local-model transports are optional in `policies/inference.yaml`.
5. Review generated changes. Model output is validated for input hash, source
   references, target versions, sensitivity and verification type. Results stay
   drafts; neither incremental jobs nor native tasks approve canonical writes.
6. After explicit user confirmation, propose selected changes and approve them
   through the CLI. Supported operations are create/supersede/merge/retract.
   Approval uses locking and recovery journals; approval dates do not imply a
   fresh factual validation. Inspect `dream` and `proposals` CLI help before use.

Use `memory.navigation` or `views build` for project topics. Incremental jobs
skip unchanged evidence and duplicate submissions are idempotent. Scheduling
and native tasks are opt-in; cloning this repository installs no automation.

## Remote processing

Only authorized public/project-public evidence may be supplied to a remote
backend. Private, confidential, secret and unknown classifications are not a
fallback source. Keep API credentials in Keychain and store references only.
The default native backend requires no local model or separate Codex CLI
process. The optional API backend needs its own configuration and credential.

## Acceptance and limits

Run `python3 scripts/validate_upgrade.py --portable` in a fresh clone. This runs
seven phase suites, upgrade regressions, syntax checks and secret scanning.
Machine-specific client wiring is checked separately in an installed vault.
The source implementation has program and connected-MCP checks; these do not
measure real-world recall accuracy or the quality of generated memories.

See [native task instructions](codex-memory-task.md) and
[public distribution](public-distribution.md).
