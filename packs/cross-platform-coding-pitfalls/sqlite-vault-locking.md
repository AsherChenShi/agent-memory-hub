---
id: "starter-cross-platform-coding-pitfalls-sqlite-vault-locking"
title: "Combine SQLite WAL with a vault lock for FTS5 writes"
type: "pitfall"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Combine SQLite WAL with a vault lock for FTS5 writes

WAL allows SQLite readers to proceed while a writer commits. It does not synchronize Markdown file changes with a derived FTS5 index across processes.

Hold one vault file lock across note mutation, recovery, and index refresh. Update the index in a SQLite transaction and verify that a second process can retry safely after contention.
