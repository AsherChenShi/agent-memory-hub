# Obsidian integration

Open the Agent Memory Hub repository as a local Obsidian vault. Enable the Bases core plugin in Obsidian 1.9 or later for the two table views.

```sh
bin/agent-memory-cli obsidian sync
bin/agent-memory-cli obsidian status
```

Open `obsidian/Dashboard.md` to see agent permissions, sensitivity counts, pending reviews, and staleness alerts. The dashboard links to the active memories and review queue tables, plus a lineage hub that connects project notes, superseded memories, and captured evidence.

Use the dashboard’s copy-ready CLI commands to approve or reject a proposal. Captured review nodes link to their evidence. Review the capture and create a proposal when it contains a durable memory. Approved changes refresh an existing dashboard. Run `obsidian sync` again after captures, rejections, or manual vault edits. The JSON status reports whether the four view files exist and gives current inventory counts.

Add the **Agent Memory Hub** bookmark group and graph color groups with this command.

```sh
bin/agent-memory-cli obsidian sync --configure-vault
```

Existing graph settings, color groups, and bookmarks are preserved. To replace the color groups, include both `--configure-vault` and `--force-colors`.

The dashboard is a local human review surface. Its links and counts can reveal the existence of private memories. Git ignores `obsidian/`, `.obsidian/`, and `.trash/`, and the MCP index and direct memory reads exclude them. Keep the vault and its generated views within the same trusted local environment.
