#!/usr/bin/env python3
"""Cross-platform, fail-closed secret backend abstraction for Agent Memory Hub.

Used by:
  - bin/agent-memory-cli            (secrets set/check/rotate)
  - bin/agent-memory-message-gateway (read tokens at use time)
  - scripts/memory_inference.py     (optional remote API credential)

Supported providers (zero third-party Python dependencies):
  - macos-keychain   macOS Keychain via `security(1)`
  - linux-libsecret  Linux Freedesktop Secret Service via `secret-tool(1)`
  - 1password-cli    Cross-platform 1Password CLI via `op(1)` (`op://...`)
  - isolated-env     Explicitly opted-in isolated env backend (CI / container /
                     Windows) — requires explicit provider selection AND
                     `AGENT_MEMORY_ALLOW_ENV_SECRETS=1`
  - auto             Resolves to `macos-keychain` on macOS and
                     `linux-libsecret` on Linux; fails closed elsewhere

Design contract:
  - `secrets/refs.yaml` stores reference pointers only — never secret values.
  - Strictly fail-closed: a missing, locked, or unavailable backend raises
    `SecretBackendError` and NEVER silently falls back to ambient env vars.
  - Never writes secret values to disk, git, or logs.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import getpass
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
REFS_PATH = ROOT / "secrets" / "refs.yaml"
DEVICES_PATH = ROOT / "secrets" / "devices.yaml"

SUPPORTED_PROVIDERS = (
    "macos-keychain",
    "linux-libsecret",
    "1password-cli",
    "isolated-env",
)
VALID_REF_PROVIDERS = SUPPORTED_PROVIDERS + ("auto",)


class SecretBackendError(Exception):
    """Raised on any secret backend failure. Always fail-closed.

    code is one of:
      SECRET_BACKEND_MISSING      - item not found in backend
      SECRET_BACKEND_LOCKED       - backend locked / interaction not allowed
      SECRET_BACKEND_UNAVAILABLE  - required CLI/service missing on this host
      SECRET_BACKEND_UNSUPPORTED  - provider or operation unsupported here
      SECRET_REF_UNKNOWN          - secret_id not in secrets/refs.yaml
      SECRET_BACKEND_ERROR        - other backend failure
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
# SecretBackend abstraction
# ---------------------------------------------------------------------------


class SecretBackend(ABC):
    """Abstract interface for all secret storage providers."""

    name: str = ""

    @abstractmethod
    def get(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> str:
        """Read secret value. Fail-closed: raise SecretBackendError on any problem."""

    @abstractmethod
    def set_interactive(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        """Prompt interactively (hidden input) and store the secret without argv/log exposure."""

    @abstractmethod
    def delete(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        """Delete a secret if present; missing item is non-fatal for rotation flows."""

    def present(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> bool:
        try:
            self.get(service, account, ref)
            return True
        except SecretBackendError as exc:
            if exc.code == "SECRET_BACKEND_MISSING":
                return False
            raise  # LOCKED / UNAVAILABLE / UNSUPPORTED must surface clearly


def _classify_security_error(stderr: str) -> str:
    low = stderr.lower()
    if "could not be found" in low or "the specified item could not be found" in low:
        return "SECRET_BACKEND_MISSING"
    if "interaction" in low or "user interaction is not allowed" in low or "locked" in low:
        return "SECRET_BACKEND_LOCKED"
    return "SECRET_BACKEND_ERROR"


class MacOSKeychainBackend(SecretBackend):
    name = "macos-keychain"

    def _require_cli(self) -> str:
        cli = shutil.which("security")
        if not cli:
            raise SecretBackendError(
                "SECRET_BACKEND_UNAVAILABLE",
                "macOS `security` CLI not found on this platform; set "
                "AGENT_MEMORY_SECRET_BACKEND to linux-libsecret, 1password-cli, or isolated-env",
            )
        return cli

    def get(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> str:
        cli = self._require_cli()
        proc = subprocess.run(
            [cli, "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True,
            text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            code = _classify_security_error(proc.stderr)
            raise SecretBackendError(code, f"{service}/{account}: {proc.stderr.strip()}")
        return proc.stdout.rstrip("\n")

    def set_interactive(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        cli = self._require_cli()
        proc = subprocess.run(
            [cli, "add-generic-password", "-U", "-s", service, "-a", account,
             "-l", f"{service} ({account})", "-w"],
        )
        if proc.returncode != 0:
            raise SecretBackendError(
                "SECRET_BACKEND_ERROR", f"failed to set {service}/{account}"
            )

    def delete(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        cli = self._require_cli()
        proc = subprocess.run(
            [cli, "delete-generic-password", "-s", service, "-a", account],
            capture_output=True,
            text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            code = _classify_security_error(proc.stderr)
            if code == "SECRET_BACKEND_MISSING":
                return
            raise SecretBackendError(code, f"{service}/{account}: {proc.stderr.strip()}")


class LinuxLibsecretBackend(SecretBackend):
    """Freedesktop Secret Service backend (GNOME Keyring / KWallet via secret-tool)."""

    name = "linux-libsecret"

    def _require_cli(self) -> str:
        cli = shutil.which("secret-tool")
        if not cli:
            raise SecretBackendError(
                "SECRET_BACKEND_UNAVAILABLE",
                "`secret-tool` (libsecret-tools) not found; install libsecret-tools "
                "or select 1password-cli / isolated-env",
            )
        return cli

    @staticmethod
    def _classify_error(stderr: str, returncode: int) -> str:
        low = stderr.lower()
        if "locked" in low or "prompt" in low or "dismissed" in low or "cannot autolaunch" in low:
            return "SECRET_BACKEND_LOCKED"
        if "dbus" in low or "no such interface" in low or "failed to connect" in low:
            return "SECRET_BACKEND_UNAVAILABLE"
        if returncode == 1 and not low.strip():
            return "SECRET_BACKEND_MISSING"
        if "not found" in low or "no matching" in low:
            return "SECRET_BACKEND_MISSING"
        return "SECRET_BACKEND_ERROR"

    def get(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> str:
        cli = self._require_cli()
        proc = subprocess.run(
            [cli, "lookup", "service", service, "account", account],
            capture_output=True,
            text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            code = self._classify_error(proc.stderr, proc.returncode)
            raise SecretBackendError(code, f"{service}/{account}: {proc.stderr.strip()}")
        value = proc.stdout.rstrip("\n")
        if not value:
            raise SecretBackendError("SECRET_BACKEND_MISSING", f"{service}/{account} is empty")
        return value

    def set_interactive(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        cli = self._require_cli()
        secret_value = getpass.getpass(f"Enter secret for {service}/{account}: ")
        if not secret_value:
            raise SecretBackendError("SECRET_BACKEND_ERROR", "empty secret refused")
        proc = subprocess.run(
            [cli, "store", f"--label={service} ({account})", "service", service, "account", account],
            input=secret_value,
            capture_output=True,
            text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            code = self._classify_error(proc.stderr, proc.returncode)
            raise SecretBackendError(code, f"failed to store {service}/{account}: {proc.stderr.strip()}")

    def delete(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        cli = self._require_cli()
        proc = subprocess.run(
            [cli, "clear", "service", service, "account", account],
            capture_output=True,
            text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            code = self._classify_error(proc.stderr, proc.returncode)
            if code == "SECRET_BACKEND_MISSING":
                return
            raise SecretBackendError(code, f"failed to clear {service}/{account}: {proc.stderr.strip()}")


class OnePasswordBackend(SecretBackend):
    """Cross-platform 1Password CLI (`op`) backend using `op://` references."""

    name = "1password-cli"

    def _require_cli(self) -> str:
        cli = shutil.which("op")
        if not cli:
            raise SecretBackendError(
                "SECRET_BACKEND_UNAVAILABLE",
                "1Password CLI (`op`) not found; install 1password-cli and sign in",
            )
        return cli

    @staticmethod
    def _resolve_op_ref(service: str, account: str, ref: Optional[Dict[str, Any]]) -> str:
        explicit = (ref or {}).get("op_ref")
        if explicit:
            op_ref = str(explicit).strip()
        else:
            vault = str((ref or {}).get("op_vault") or os.environ.get("AGENT_MEMORY_OP_VAULT") or "Private").strip()
            op_ref = f"op://{vault}/{service}/{account}"
        if not op_ref.startswith("op://") or len(op_ref.split("/")) < 5:
            raise SecretBackendError("SECRET_BACKEND_ERROR", f"invalid 1Password reference: {op_ref!r}")
        return op_ref

    @staticmethod
    def _classify_error(stderr: str) -> str:
        low = stderr.lower()
        if "not found" in low or "isn't an item" in low or "no item" in low or "does not have a field" in low:
            return "SECRET_BACKEND_MISSING"
        if "not signed in" in low or "locked" in low or "biometric" in low or "session expired" in low or "account is not" in low:
            return "SECRET_BACKEND_LOCKED"
        return "SECRET_BACKEND_ERROR"

    def get(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> str:
        cli = self._require_cli()
        op_ref = self._resolve_op_ref(service, account, ref)
        proc = subprocess.run(
            [cli, "read", "--no-newline", op_ref],
            capture_output=True,
            text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            code = self._classify_error(proc.stderr)
            raise SecretBackendError(code, f"{op_ref}: {proc.stderr.strip()}")
        return proc.stdout.rstrip("\n")

    def set_interactive(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        self._require_cli()
        op_ref = self._resolve_op_ref(service, account, ref)
        raise SecretBackendError(
            "SECRET_BACKEND_UNSUPPORTED",
            f"manage 1Password item directly in 1Password app or `op item edit` for {op_ref}",
        )

    def delete(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        self._require_cli()
        op_ref = self._resolve_op_ref(service, account, ref)
        raise SecretBackendError(
            "SECRET_BACKEND_UNSUPPORTED",
            f"remove or archive 1Password item directly in 1Password for {op_ref}",
        )


class IsolatedEnvBackend(SecretBackend):
    """Explicitly opted-in isolated environment variable backend (CI / container / Windows).

    Never acts as a silent fallback: requires BOTH selecting `isolated-env`
    AND setting `AGENT_MEMORY_ALLOW_ENV_SECRETS=1`. Only reads the dedicated
    `AGENT_MEMORY_SECRET_<ID>` (or explicit `env_var` declared in refs.yaml).
    """

    name = "isolated-env"

    @staticmethod
    def _env_var_name(service: str, account: str, ref: Optional[Dict[str, Any]]) -> str:
        explicit = (ref or {}).get("env_var")
        if explicit:
            name = str(explicit).strip()
        else:
            raw = f"{service}_{account}"
            name = "AGENT_MEMORY_SECRET_" + re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_").upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,127}", name):
            raise SecretBackendError("SECRET_BACKEND_ERROR", f"invalid env_var name: {name!r}")
        return name

    def get(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> str:
        if os.environ.get("AGENT_MEMORY_ALLOW_ENV_SECRETS") != "1":
            raise SecretBackendError(
                "SECRET_BACKEND_LOCKED",
                "isolated-env backend requires AGENT_MEMORY_ALLOW_ENV_SECRETS=1",
            )
        var = self._env_var_name(service, account, ref)
        value = os.environ.get(var, "")
        if not value:
            raise SecretBackendError("SECRET_BACKEND_MISSING", f"environment variable {var} is not set")
        return value

    def set_interactive(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        var = self._env_var_name(service, account, ref)
        raise SecretBackendError(
            "SECRET_BACKEND_UNSUPPORTED",
            f"isolated-env is read-only; inject {var} via your CI/container secret manager",
        )

    def delete(self, service: str, account: str, ref: Optional[Dict[str, Any]] = None) -> None:
        var = self._env_var_name(service, account, ref)
        raise SecretBackendError(
            "SECRET_BACKEND_UNSUPPORTED",
            f"isolated-env is read-only; unset {var} in your CI/container environment",
        )


_BACKENDS: Dict[str, SecretBackend] = {
    "macos-keychain": MacOSKeychainBackend(),
    "linux-libsecret": LinuxLibsecretBackend(),
    "1password-cli": OnePasswordBackend(),
    "isolated-env": IsolatedEnvBackend(),
}


def resolve_provider(ref: Optional[Dict[str, Any]] = None, provider: Optional[str] = None, platform: Optional[str] = None) -> str:
    """Determine the effective provider without any silent fallback."""
    chosen = (
        provider
        or os.environ.get("AGENT_MEMORY_SECRET_BACKEND", "").strip()
        or str((ref or {}).get("provider") or "auto").strip()
    )
    if chosen == "auto":
        plat = platform or sys.platform
        if plat == "darwin":
            return "macos-keychain"
        if plat.startswith("linux"):
            return "linux-libsecret"
        raise SecretBackendError(
            "SECRET_BACKEND_UNSUPPORTED",
            f"no native OS backend for platform {plat!r}; set "
            "AGENT_MEMORY_SECRET_BACKEND to 1password-cli or isolated-env",
        )
    if chosen not in _BACKENDS:
        raise SecretBackendError(
            "SECRET_BACKEND_UNSUPPORTED",
            f"unsupported secret provider {chosen!r}; expected one of {', '.join(SUPPORTED_PROVIDERS)}",
        )
    return chosen


def get_backend(provider: Optional[str] = None, ref: Optional[Dict[str, Any]] = None, platform: Optional[str] = None) -> SecretBackend:
    return _BACKENDS[resolve_provider(ref=ref, provider=provider, platform=platform)]


# ---------------------------------------------------------------------------
# Backward-compatible macOS Keychain helpers
# ---------------------------------------------------------------------------


def keychain_get(service: str, account: str) -> str:
    """Read a password from macOS Keychain. Fail-closed: raise on any problem."""
    return _BACKENDS["macos-keychain"].get(service, account)


def keychain_set_interactive(service: str, account: str) -> None:
    """Write/update a macOS Keychain item via security's own hidden prompt."""
    _BACKENDS["macos-keychain"].set_interactive(service, account)


def keychain_delete(service: str, account: str) -> None:
    _BACKENDS["macos-keychain"].delete(service, account)


def keychain_present(service: str, account: str) -> bool:
    return _BACKENDS["macos-keychain"].present(service, account)


# ---------------------------------------------------------------------------
# High-level provider-agnostic API
# ---------------------------------------------------------------------------


def get_secret(secret_id: str, provider: Optional[str] = None) -> str:
    """Resolve secret_id via refs.yaml and read its value from the configured backend.

    Fail-closed: never falls back silently to ambient env vars or files.
    """
    service, account, ref = resolve(secret_id)
    effective = resolve_provider(ref=ref, provider=provider)
    if effective == "macos-keychain":
        return keychain_get(service, account)
    return _BACKENDS[effective].get(service, account, ref)


def set_secret_interactive(secret_id: str, provider: Optional[str] = None) -> str:
    """Prompt interactively and store secret_id in the resolved backend."""
    service, account, ref = resolve(secret_id)
    effective = resolve_provider(ref=ref, provider=provider)
    if effective == "macos-keychain":
        keychain_set_interactive(service, account)
    else:
        _BACKENDS[effective].set_interactive(service, account, ref)
    return effective


def delete_secret(secret_id: str, provider: Optional[str] = None) -> str:
    service, account, ref = resolve(secret_id)
    effective = resolve_provider(ref=ref, provider=provider)
    if effective == "macos-keychain":
        keychain_delete(service, account)
    else:
        _BACKENDS[effective].delete(service, account, ref)
    return effective


def secret_present(secret_id: str, provider: Optional[str] = None) -> bool:
    service, account, ref = resolve(secret_id)
    effective = resolve_provider(ref=ref, provider=provider)
    if effective == "macos-keychain":
        return keychain_present(service, account)
    return _BACKENDS[effective].present(service, account, ref)
