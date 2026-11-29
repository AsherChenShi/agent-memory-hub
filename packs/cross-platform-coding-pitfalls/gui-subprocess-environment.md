---
id: "starter-cross-platform-coding-pitfalls-gui-subprocess-environment"
title: "Account for minimal PATH and locale in macOS GUI processes"
type: "pitfall"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Account for minimal PATH and locale in macOS GUI processes

A macOS app opened from Finder, including an Electron app, can launch children with a shorter PATH and different locale than an interactive terminal. A command that succeeds in the terminal can fail to find its runtime or decode text in the GUI.

Resolve the executable explicitly or build a predictable child PATH from known directories. Set a supported UTF-8 locale when required, and verify the command through the actual desktop entry point.
