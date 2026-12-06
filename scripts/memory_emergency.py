"""Local emergency state shared by the agent-facing gate and human CLI."""
import datetime as dt
import json
import os
from pathlib import Path

from memory_episodes import clean_content, local_path, private_write, safe_path, vault_lock

MODES = ("normal", "restricted", "shutdown")
STATE_FILE = "logs/emergency-state.json"


class EmergencyError(PermissionError):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


def read_state(root, parse_policy):
    def corrupt():
        return dict(mode="restricted", source="corrupt_fail_closed",
                    reason="Emergency state is unreadable or invalid.", updated_at=None)

    try:
        runtime = Path(root) / STATE_FILE
        if runtime.is_symlink():
            return corrupt()
        try:
            state = json.loads(safe_path(root, STATE_FILE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            policy_path = safe_path(root, "policies/emergency-switch.yaml")
            try:
                policy = parse_policy(policy_path.read_text(encoding="utf-8"), strict=True)
            except FileNotFoundError:
                # Legacy installations and minimal vaults have no switch policy.
                policy = {"mode": "normal"}
            if not isinstance(policy, dict) or policy.get("mode") not in MODES:
                return corrupt()
            return dict(mode=policy["mode"], source="policy_default", reason=None, updated_at=None)
        if not isinstance(state, dict) or state.get("mode") not in MODES:
            return corrupt()
        reason, updated_at = state.get("reason"), state.get("updated_at")
        if (reason is not None and not isinstance(reason, str)
                or updated_at is not None and not isinstance(updated_at, str)):
            return corrupt()
        return dict(mode=state["mode"], source="runtime_state", reason=reason, updated_at=updated_at)
    except (OSError, ValueError, RuntimeError):
        return corrupt()


def require_access(mode, *, write=False):
    if mode == "shutdown":
        raise EmergencyError("MCP_SHUTDOWN", "Agent Memory MCP is shut down.")
    if write and mode == "restricted":
        raise EmergencyError("EMERGENCY_RESTRICTED", "Agent mutations are blocked in restricted mode.")


def set_state(root, parse_policy, mode, reason):
    reason = clean_content(reason.strip())
    if not reason:
        raise ValueError("--reason must be non-empty")
    if mode not in MODES:
        raise ValueError("invalid emergency mode")
    with vault_lock(root):
        old = read_state(root, parse_policy)
        state = dict(mode=mode, reason=reason, updated_at=dt.datetime.now(dt.timezone.utc).isoformat())
        path = local_path(Path(root), "logs") / "emergency-state.json"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        audit = local_path(Path(root), "logs/emergency.ndjson")
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(audit, flags, 0o600), "a", encoding="utf-8") as handle:
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o600)
            private_write(path, json.dumps(state, ensure_ascii=False) + "\n")
            entry = {**state, "previous_mode": old["mode"], "previous_source": old["source"]}
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    return {**state, "source": "runtime_state"}
