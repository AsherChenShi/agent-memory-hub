#!/usr/bin/env python3
"""Shared macOS Keychain secret backend for Personal Agent Memory.

Used by:
  - bin/agent-memory-cli            (secrets set/check/rotate)
  - bin/agent-memory-message-gateway (read tokens at use time)

Design contract (see design doc §12.1):
  - Secrets live in macOS Keychain, addressed by service + account.
  - secrets/refs.yaml maps a logical secret_id -> Keychain item + policy.
  - NO env-var fallback. A missing/locked Keychain item is fail-closed:
    raise SecretBackendError, never silently substitute another source.
  - This module never writes secret values to disk, git, or logs.

Zero third-party dependencies. YAML parsing reuses agent-memory-mcp's
yaml_like_load so refs.yaml is parsed by the same tested code path as the
policy files.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
REFS_PATH = ROOT / "secrets" / "refs.yaml"
DEVICES_PATH = ROOT / "secrets" / "devices.yaml"


class SecretBackendError(Exception):
    """Raised on any secret backend failure. Always fail-closed.

    code is one of:
      SECRET_BACKEND_MISSING  - Keychain item not found
      SECRET_BACKEND_LOCKED   - Keychain locked / interaction not allowed
      SECRET_REF_UNKNOWN      - secret_id not in refs.yaml
      SECRET_BACKEND_ERROR    - other security(1) failure
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# YAML loading (reuse agent-memory-mcp's parser; fall back to pyyaml)
# ---------------------------------------------------------------------------

_yaml_like_load = None


def _load_yaml_parser():
    global _yaml_like_load
    if _yaml_like_load is not None:
        return _yaml_like_load
    mcp_path = ROOT / "bin" / "agent-memory-mcp"
    try:
        # agent-memory-mcp has no .py suffix, so spec_from_file_location can't
        # infer a loader (returns None) and the parser would silently fall back
        # to PyYAML. Use SourceFileLoader explicitly so the zero-dependency
        # parser path actually runs.
        loader = importlib.machinery.SourceFileLoader("_amm_for_secrets", str(mcp_path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)  # safe: mcp guards main() under __main__
        _yaml_like_load = module.yaml_like_load
        return _yaml_like_load
    except Exception:
        try:
            import yaml  # type: ignore

            _yaml_like_load = yaml.safe_load
            return _yaml_like_load
        except Exception as exc:  # pragma: no cover
            raise SecretBackendError(
                "SECRET_BACKEND_ERROR", f"no YAML parser available: {exc}"
            )


def load_refs() -> Dict[str, Any]:
    if not REFS_PATH.exists():
        raise SecretBackendError(
            "SECRET_BACKEND_ERROR", f"missing registry: {REFS_PATH}"
        )
    parse = _load_yaml_parser()
    data = parse(REFS_PATH.read_text(encoding="utf-8")) or {}
    if "secrets" not in data:
        raise SecretBackendError(
            "SECRET_BACKEND_ERROR", "refs.yaml missing top-level 'secrets'"
        )
    return data


def resolve(secret_id: str) -> Tuple[str, str, Dict[str, Any]]:
    """Return (service, account, ref) for a secret_id, or raise."""
    refs = load_refs()
    ref = refs["secrets"].get(secret_id)
    if not ref:
        raise SecretBackendError(
            "SECRET_REF_UNKNOWN", f"{secret_id} not in secrets/refs.yaml"
        )
    service = ref.get("service")
    account = ref.get("account")
    if not service or not account:
        raise SecretBackendError(
            "SECRET_BACKEND_ERROR",
            f"{secret_id} missing service/account in refs.yaml",
        )
    return service, account, ref


def required_here() -> List[str]:
    refs = load_refs()
    value = refs.get("required_here") or []
    return [str(x) for x in value]


# ---------------------------------------------------------------------------
# Keychain operations
# ---------------------------------------------------------------------------


def _classify_security_error(stderr: str) -> str:
    low = stderr.lower()
    if "could not be found" in low or "the specified item could not be found" in low:
        return "SECRET_BACKEND_MISSING"
    if "interaction" in low or "user interaction is not allowed" in low or "locked" in low:
        return "SECRET_BACKEND_LOCKED"
    return "SECRET_BACKEND_ERROR"


def keychain_get(service: str, account: str) -> str:
    """Read a password from Keychain. Fail-closed: raise on any problem."""
    proc = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        code = _classify_security_error(proc.stderr)
        raise SecretBackendError(code, f"{service}/{account}: {proc.stderr.strip()}")
    # security appends a trailing newline.
    return proc.stdout.rstrip("\n")


def keychain_set_interactive(service: str, account: str) -> None:
    """Write/update a Keychain item via security's own hidden prompt.

    The value is never read into Python, never passed on argv, never logged.
    security(1) prompts on the controlling terminal with hidden input.
    """
    proc = subprocess.run(
        ["security", "add-generic-password", "-U", "-s", service, "-a", account,
         "-l", f"{service} ({account})", "-w"],
    )
    if proc.returncode != 0:
        raise SecretBackendError(
            "SECRET_BACKEND_ERROR", f"failed to set {service}/{account}"
        )


def keychain_delete(service: str, account: str) -> None:
    proc = subprocess.run(
        ["security", "delete-generic-password", "-s", service, "-a", account],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        code = _classify_security_error(proc.stderr)
        # Deleting a missing item is not fatal for rotation flows.
        if code == "SECRET_BACKEND_MISSING":
            return
        raise SecretBackendError(code, f"{service}/{account}: {proc.stderr.strip()}")


def keychain_present(service: str, account: str) -> bool:
    try:
        keychain_get(service, account)
        return True
    except SecretBackendError as exc:
        if exc.code == "SECRET_BACKEND_MISSING":
            return False
        raise  # LOCKED or other errors must surface, not look like "absent"


# ---------------------------------------------------------------------------
# High-level API
# ---------------------------------------------------------------------------


def get_secret(secret_id: str) -> str:
    """Resolve secret_id via refs.yaml and read its value from Keychain.

    Fail-closed: never falls back to env vars or files.
    """
    service, account, _ref = resolve(secret_id)
    return keychain_get(service, account)


def secret_present(secret_id: str) -> bool:
    service, account, _ref = resolve(secret_id)
    return keychain_present(service, account)
