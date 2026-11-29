# Obsidian integration

Open the Agent Memory Hub repository as a local vault in **Obsidian Desktop 1.5+**. From the repository root, run:

```sh
bin/agent-memory-cli obsidian sync --configure-vault
bin/agent-memory-cli obsidian status
```

Reload Obsidian, then go to **Settings → Community plugins → Turn on community plugins** and check that **Agent Memory Hub** is enabled. The installer copies the plugin into the vault, preserves existing community plugin entries, and adds the Hub bookmark group and graph colors. Use `--configure-vault --force-colors` to replace existing graph colors with the six Hub groups. The status command reports whether the plugin files are installed and whether the ID is listed in the vault’s config.

The console opens on the first load. Reopen it from the shield ribbon icon, the **打开可视化治理台** command, or `obsidian://agent-memory-hub`. Add `?graph=1` to the URI to open the global graph beside the console.

## Console 2.0

- **Action-First Home** links to pending reviews, unresolved conflicts, and other items that need attention.
- **Recall Debugger** runs a recall simulation and displays the selected memories, their ranking explanations, and the candidates filtered out by governance.
- **Conflict Resolver** shows competing active notes and lets you preview a keep or merge proposal before submitting it for review.
- **Active-Note Inspector Sidebar** follows the current note and shows Agent exposure, recall counts, feedback, and topic conflicts. Open it with **打开当前笔记透视侧栏**.
- **Timeline** shows memory changes and opens the generated `obsidian/Lineage.canvas` for supersession, conflict, and evidence links.

Approving or rejecting a proposal takes a separate confirmation in the console. Python applies the change through the existing CLI, and approvals record `obsidian_ui` in the audit metadata. The exposure simulator shows the Python authorization result for every active canonical memory, including entries the selected Agent would be denied. Keep the console and `obsidian data` output within the trusted local vault environment.

The console links to the Markdown overview in `obsidian/Dashboard.md`. That file also links to the lineage hub and optional table views. Enable the Bases core plugin in Obsidian 1.9+ to use the tables. **刷新数据** regenerates these views and refreshes the console. For a terminal-only refresh, run `bin/agent-memory-cli obsidian sync`.

Active memory notes can declare `anchors: [src/module.py, tests/test_module.py]` in frontmatter. Each path is relative to the repository. The console and dashboard check the vault root by default. Pass `--repo <path>` to `obsidian data`, `obsidian sync`, or `hygiene anchors` to check a separate checkout. The console’s **仅看异常** filter includes missing or invalid anchors, memories with at least two misleading signals, and stale memories. The stale count remains available separately.

Use **👍 有用** or **👎 误导** on an active memory to record a local feedback signal. The terminal equivalent is `bin/agent-memory-cli hygiene feedback <id> --signal helpful` (or `--signal misleading`). Feedback is retained in the gitignored `logs/memory-feedback.ndjson` and restored when the SQLite index is rebuilt. Two misleading signals move the memory behind unflagged search and context-pack matches. Canonical status stays under the existing review workflow.

Git ignores `obsidian/`, `.obsidian/`, and `.trash/`. MCP indexing and direct reads exclude those paths and the tracked plugin source in `integrations/`.
