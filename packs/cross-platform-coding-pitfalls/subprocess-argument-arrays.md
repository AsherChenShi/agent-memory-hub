---
id: "starter-cross-platform-coding-pitfalls-subprocess-argument-arrays"
title: "Pass untrusted titles as subprocess arguments"
type: "pitfall"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Pass untrusted titles as subprocess arguments

Interpolating a note title or filename into a shell command can let shell syntax change the command. Use `execFile` or `subprocess.run([...])` with a fixed executable and an argument array, leaving shell execution disabled.

Use the receiving command's option terminator or explicit value syntax where applicable, since argument arrays still let that command interpret option-like values. Test with spaces, quotes, and leading dashes.
