---
id: "starter-cross-platform-coding-pitfalls-yaml-wikilinks"
title: "Quote WikiLinks in YAML frontmatter"
type: "pitfall"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Quote WikiLinks in YAML frontmatter

YAML reads an unquoted `[[WikiLink]]` as nested flow sequences. Code that expects a string link then receives an array of arrays.

Write a scalar as `related: "[[WikiLink]]"`. Inside a YAML list, quote each WikiLink individually and check that frontmatter parsing returns strings.
