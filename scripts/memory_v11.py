"""Clean Core mode, pack accounting and host-only receipt context."""
from contextvars import ContextVar
import os
import re

HOST_TASK = ContextVar("v11_host_task", default=None)
MCP_CALL = ContextVar("v11_mcp_call", default=False)
RELOAD = "Required memory rules incomplete. Stop and reload with a larger budget."


def enabled():
    """Clean Core is the default. A host workspace lock forbids rollback."""
    mode = os.environ.get("AMH_V11", "").strip()
    if mode in ("", "on", "all", "binding", "1", "true"):
        return True
    if mode in ("off", "0", "false", "legacy"):
        return "AMH_WORKSPACE_LOCK" in os.environ
    raise ValueError("unsupported AMH_V11 mode")


def wants_sources(task):
    """The separate raw-source pass only returns external pointers, never instructions."""
    return bool(re.search(r"原文|出处|来源|引用|外部|证据|文献|资料|\b(?:sources?|evidence|references?|citations?|original)\b",
                          task, re.I))


def brief(item, summary, protected, raw):
    return (not protected and not raw and item["access"] == "allow"
            and item.get("status") == "active" and bool(summary)
            and len(summary.encode()) <= 240 and not item.get("risk_flags"))


def reload_notice(limit, reasons):
    msg = RELOAD
    if "rule_count" in reasons or "rule_unavailable" in reasons:
        msg = "Required memory rules incomplete. Stop and verify the governing sources before reloading."
    return next((s for s in (msg, "STOP: reload rules", "STOP") if len(s.encode()) <= limit), "")


def annotate(pack, *, strict, delegated, auto, reasons, encode_metadata):
    """Count text payloads at their actual boundary, never infer model usage."""
    pack.update(entry_point=("delegated" if delegated else "strict_read" if strict else
                             "auto_recall" if auto else "mcp" if MCP_CALL.get() else "local"),
                rules_incomplete_reasons=reasons, content_bytes=len(pack["content"].encode()),
                metadata_bytes=None, injected_bytes=None)
    # Only a local deployment that knows its client adapter can opt in.
    # Never treat a tool argument, hook stdout or the ID of a caller as proof.
    supported = {item.strip() for item in os.getenv("AMH_RECEIPT_CAPABLE", "").split(",")}
    if (not strict and not delegated and pack["agent"] in ("codex", "antigravity")
            and f"{pack['agent']}:{pack['entry_point']}" in supported):
        pack["receipt_capable"] = True
    # Only a trusted in-process launcher may bind an attempt. Classify it
    # before invoking the client so a timeout cannot become natural traffic.
    host = HOST_TASK.get()
    if host and pack["entry_point"] == "local" and host[0] == pack["agent"]:
        pack.update(receipt_capable=True, task_id=host[1], probe=host[2], task_adapter="native-v1")
    if MCP_CALL.get():
        # One serialization plus the digit width of the self-inclusive length.
        pack["metadata_bytes"] = 0
        base = len(encode_metadata(pack).encode()) - 1
        pack["metadata_bytes"] = base + len(str(base + len(str(base))))


LOG_KEYS = ("task_adapter", "task_id", "probe", "entry_point", "engine_version", "rules_incomplete_reasons", "content_bytes",
            "metadata_bytes", "injected_bytes", "action", "receipt_capable",
            "invalid_scope_count")
