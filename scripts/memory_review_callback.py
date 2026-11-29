"""Offline HMAC verification and single-proposal review for a trusted adapter.

Sign the UTF-8 JSON object with sorted keys, compact separators and unescaped
Unicode. Pass its hexadecimal HMAC-SHA256 digest as the signature. The adapter
authenticates the reviewer and includes a signed reason for a rejection.
"""
from contextlib import closing
import hmac
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path

import memory_changes
from memory_episodes import vault_lock
from memory_tiers import governance_pool, proposal_tier, read_pending, resolve_approval_target
import secret_backend

DEFAULT_SIGNING_REF = "feishu_verification_token"


def _load_mcp(root):
    code = Path(__file__).resolve().parents[1] / "bin" / "agent-memory-mcp"
    loader = SourceFileLoader("_review_callback_mcp", str(code))
    mcp = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(mcp)
    mcp.ROOT = root
    mcp.DB_PATH = root / "indexes" / "memory.sqlite"
    mcp.SOURCE_INDEX_PATH = root / "indexes" / "source-index.json"
    return mcp


def verify_and_apply(root, payload, signature, secret=None, *, secret_id=DEFAULT_SIGNING_REF):
    if not isinstance(signature, str) or len(signature) != 64 or not signature.isascii():
        raise PermissionError("missing or invalid HMAC signature")
    if not isinstance(payload, dict):
        raise ValueError("callback payload must be an object")
    # Hold an independent copy of exactly the fields covered by the signature.
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    key = secret_backend.get_secret(secret_id) if secret is None else secret
    if not isinstance(key, (str, bytes)) or not key:
        raise PermissionError("callback signing secret is unavailable")
    if isinstance(key, str):
        key = key.encode("utf-8")
    expected = hmac.digest(key, encoded, "sha256").hex()
    if not hmac.compare_digest(expected, signature):
        raise PermissionError("missing or invalid HMAC signature")

    request = json.loads(encoded)
    action, proposal_id = request.get("action"), request.get("proposal_id")
    reason = request.get("reason")
    if action not in ("approve", "reject"):
        raise ValueError("invalid review action")
    if action == "reject" and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError("rejection requires a non-empty reason")

    root = Path(root).resolve()
    mcp = _load_mcp(root)
    with vault_lock(root):
        memory_changes.recover(root)
        path, meta, body = read_pending(root, mcp, proposal_id)
        mcp._refresh_index()
        with closing(mcp.connect_db()) as conn:
            tier = proposal_tier(conn, mcp, meta, body, list(governance_pool(conn)))
        if action == "reject":
            return memory_changes.reject(root, mcp, path, meta, body, reason)
        if tier == "L3":
            raise PermissionError("L3 proposals require local review")
        target = resolve_approval_target(root, None, str(meta.get("type") or "knowledge_node"))
        return memory_changes.approve(root, mcp, path, meta, body, target, "feishu_callback")
