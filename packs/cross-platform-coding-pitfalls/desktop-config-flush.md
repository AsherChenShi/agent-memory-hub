---
id: "starter-cross-platform-coding-pitfalls-desktop-config-flush"
title: "Wait for the desktop app to finish flushing configuration"
type: "pitfall"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Wait for the desktop app to finish flushing configuration

Obsidian and other desktop apps can hold settings in memory and write them during shutdown. Editing `.obsidian` or app JSON while the process is running, or while it is still exiting, can cause the app to overwrite the external edit.

Wait for the app process to exit before changing settings externally. Re-read the file, preserve unrelated settings, write atomically, then relaunch and verify the result.
