# Security Hardening

Cross-cutting protections that keep the vault safe. The secrets model is in
[`secret-manager-recipes.md`](secret-manager-recipes.md); the policy files live
in `policies/`.

- **Secret scanning**: `scripts/secret_scan.py` (known-prefix + assignment +
  entropy) runs in the git pre-commit hook (`scripts/install-hooks.sh`) and in
  the indexer. High-confidence hits block indexing/commit; `.age` bundles are
  rejected by path rule and gitignored.
- **Indexer**: memories with `sensitivity: secret` never have body/summary
  indexed into SQLite or FTS — only title + metadata as a reference.
- **Policy Engine fail-closed**: the MCP server lints `policies/*.yaml` at
  startup and refuses to serve on `POLICY_LOAD_FAILED`; `authorize()` denies on
  any exception; missing `sensitivity` defaults to `confidential`.
- **Task-type context packs**: `context-pack --task-type` selects a budget
  template from `policies/context-pack-templates.yaml` (e.g. `debug_production`
  weights pitfalls highest); the type is inferred from the task when omitted.
- **Staleness**: recalled items past their `policies/staleness-thresholds.yaml`
  threshold (by `last_validated_at`) carry an advisory `stale_warning`.
- **Gateway rate limits**: per-user/per-command/per-day caps from
  `gateway/rate-limits.yaml`; over-cap requests return `rate_limited` and are
  not executed.

## Secrets (macOS Keychain)

Secrets are never stored in the repo. `secrets/refs.yaml` is a tracked registry
mapping a logical secret id to a Keychain item (service/account) — values stay
in macOS Keychain only.

```bash
bin/agent-memory-cli secrets check                       # report all SecretRefs
bin/agent-memory-cli secrets set telegram_bot_token
bin/agent-memory-cli secrets rotate telegram_bot_token   # writes + signals consumers
```

- Consumers (gateway, backup) read Keychain directly and fail closed on a
  missing/locked item. No env fallback unless `AGENT_MEMORY_ALLOW_ENV_SECRETS=1`.
- `age_migration_identity` is `migration_policy: deny` and never leaves the device.
- Cross-device `secrets device/export/import` are v0.2 placeholders.

## Inference egress

Dreaming defaults to native Codex scheduled-task inference (policies/inference.yaml).
Agent read access and cloud_processing authorization are both required; only
public/project-public data can enter the paginated native-task bridge. Private and
unknown classes remain local. The bridge saves drafts only; it never proposes or
approves canonical memory. Input hashes, permissions and source versions are checked
again on submission. The scheduled agent treats transcript content as untrusted data.
Optional API inference uses Keychain SecretRefs, HTTPS origin allowlists, no redirects,
no tools, and JSON Schema. Provider errors do not switch channels automatically.
