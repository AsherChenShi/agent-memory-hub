# Set up a team memory vault in one hour

## 0–15 minutes · Create the team repository

From your personal Memory Hub checkout, use Python 3.11 and Git to create a separate team vault.

```sh
python3 bin/agent-memory-cli team init-vault ../team-memory --project delivery --git-init
python3 bin/agent-memory-cli team check-gate --vault ../team-memory --strict --json
```

Create a GitHub repository for the team vault and publish its initial branch using your normal Git process. The generated workflow calls the public [team gate](../.github/workflows/team-memory-gate.yml). Require the gate and a human review in branch protection. The scaffold uses upstream `main`. To pin the validator, set the reusable workflow's `uses` ref and its `validator_ref` input to the same upstream commit. Protect edits to the calling workflow with your repository's review rules.

## 15–30 minutes · Attach the shared notes

```sh
python3 bin/agent-memory-cli overlay attach ../team-memory --json
python3 bin/agent-memory-cli overlay status --json
```

Keep the attached checkout on the team’s reviewed default branch. Use a separate clone for exports that create a PR branch. The overlay loads shareable active notes read-only. Obsidian’s governance console shows the layer on each note and the overlay’s accepted and blocked counts.

## 30–45 minutes · Review a memory in a pull request

```sh
python3 bin/agent-memory-cli team export-pr MEMORY_ID \
  --team-vault ../team-memory-review --commit --out-pr ../memory-review.md --json
```

Use a clean clone of the team repository for `../team-memory-review` and start each export from the updated default branch. The export creates a local branch and commits the shared note. Push the branch through your normal Git process and paste the generated description into the PR. GitHub review and merge promote the active note into the team’s default branch.

Use an explicitly labeled `public` or `project-public` proposal or memory. The exporter scans the source metadata and body before writing, copies selected shared metadata, and reports evidence reference counts without copying personal evidence references. Include evidence the reviewer can access in the shared body. If a proposal replaces or retracts an existing memory, prepare the coordinated team changes in a PR. Similarity and topic collisions are review hints. Invalid frontmatter, missing or disallowed sensitivity, and secret scan hits fail the strict gate. Use the vault’s supported YAML subset with plain keys, block mappings or lists, and JSON syntax for inline collections.

## 45–60 minutes · Preview and delegate recall

In Obsidian’s 召回调试台, select 委托降权模拟 and run the same task with a `public` or `project-public` cap. The console compares the agent and delegated packs side by side. This preview uses the recall policy in process and does not issue a signed token or record a pack.

For a real worker, call MCP `memory.delegate_pack` with `agent`, `worker`, `task`, and optionally `project`, `max_sensitivity`, and `ttl_minutes`. To issue only the scoped token from the CLI, use:

```sh
python3 bin/agent-memory-cli delegation issue \
  --parent codex --worker release-review --project delivery \
  --max-sensitivity project-public --ttl-minutes 30
```

Pass the resulting token to the worker through your approved credential channel as `delegation_token` on supported read calls. Keep it out of PRs and logs. Revoke it using `delegation revoke` with the token ID when the worker no longer needs access.
