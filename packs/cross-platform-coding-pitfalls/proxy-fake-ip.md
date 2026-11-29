---
id: "starter-cross-platform-coding-pitfalls-proxy-fake-ip"
title: "Reject proxy Fake-IP addresses at the SSRF boundary"
type: "pitfall"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Reject proxy Fake-IP addresses at the SSRF boundary

A local proxy may return synthetic DNS answers from the benchmarking range `198.18.0.0/15`. A destination check that rejects only private and loopback addresses can miss these proxy-routed addresses.

For direct fetchers, deny the Fake-IP range when checking DNS results and redirects. If a trusted proxy intentionally uses Fake-IP, enforce the destination policy where the proxy resolves and connects upstream. Verify the policy with a synthetic DNS fixture.
