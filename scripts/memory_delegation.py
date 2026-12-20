"""Capability tokens for read-only worker calls."""
import base64
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
import time

from memory_episodes import private_write, vault_lock
from memory_episodes import local_path
from memory_workboard import TASK_ID_PATTERN
import secret_backend

LEVELS = ("public", "project-public")
WORKER_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}"
JTI_PATTERN = r"[a-f0-9]{32}"
PREFIX = "amh_del_"
REVOKED = "logs/delegation-revoked.json"
active = ContextVar("active_delegation", default=None)


class DelegationError(PermissionError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def read_only():
    return DelegationError("DELEGATION_READ_ONLY", "Delegation permits scoped memory reads only")


def key(root, *, create):
    override = os.environ.get("AGENT_MEMORY_DELEGATION_SECRET")
    if override is not None:
        if not override:
            raise ValueError("empty delegation secret override")
        return override.encode()
    try:
        value = secret_backend.get_secret("delegation_hmac_secret")
    except secret_backend.SecretBackendError as exc:
        absent = exc.code in {"SECRET_REF_UNKNOWN", "SECRET_BACKEND_MISSING"}
        unavailable_default = (exc.code == "SECRET_BACKEND_UNAVAILABLE"
                               and not os.environ.get("AGENT_MEMORY_SECRET_BACKEND")
                               and sys.platform != "darwin")
        if not absent and not unavailable_default:
            raise ValueError("delegation secret backend could not be read") from None
    else:
        if not value:
            raise ValueError("empty delegation secret in backend")
        return value.encode()

    return local_key(root, create=create)


def local_key(root, *, create):
    if os.name == "nt":
        raise ValueError("local delegation keys require POSIX permissions; configure a secret backend on Windows")
    path = local_path(root, "indexes/delegation-hmac.key")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if not create:
            raise
        with vault_lock(root):
            if not path.exists():
                private_write(path, secrets.token_bytes(32), overwrite=False)
        return local_key(root, create=False)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("delegation key must be a private regular file")
        value = handle.read(33)
    if len(value) != 32:
        raise ValueError("invalid local delegation key")
    return value


def encode(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def decode(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid encoding")
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if encode(raw) != value:
        raise ValueError("noncanonical encoding")
    return raw


def validate_scope(worker, project, task_id):
    if not isinstance(worker, str) or not re.fullmatch(WORKER_PATTERN, worker):
        raise ValueError("invalid worker label")
    if project is not None and (not isinstance(project, str) or not project.strip()
                                or project != project.strip() or len(project) > 256):
        raise ValueError("invalid project")
    if task_id is not None and (not isinstance(task_id, str) or not re.fullmatch(TASK_ID_PATTERN, task_id)):
        raise ValueError("invalid workboard task_id")


def signature_for(root, signed, *, create):
    # A Keychain item can be shared by installations on the same host.
    message = b"agent-memory-delegation\0" + os.fsencode(root.resolve()) + b"\0" + signed.encode()
    return hmac.digest(key(root, create=create), message, hashlib.sha256)


def issue(root, parent, policy, worker, *, max_sensitivity="public", project=None,
          ttl_minutes=30, task_id=None, now=None):
    if active.get() is not None or not policy.get("write_mode") or policy["write_mode"] == "none":
        raise read_only()
    validate_scope(worker, project, task_id)
    cap = policy.get("max_sensitivity")
    if (max_sensitivity not in LEVELS or cap not in (*LEVELS, "local-private", "confidential", "secret")
            or cap == "public" and max_sensitivity != "public"):
        raise ValueError("delegated sensitivity must be public or project-public and within the parent cap")
    if type(ttl_minutes) is not int or ttl_minutes < 1:
        raise ValueError("ttl_minutes must be an integer of at least 1")
    iat = int(time.time() if now is None else now)
    claims = dict(jti=secrets.token_hex(16), parent=parent, worker=worker,
                  max_sensitivity=max_sensitivity, project=project, task_id=task_id,
                  iat=iat, exp=iat + min(ttl_minutes, 240) * 60, write_mode="none")
    payload = encode(json.dumps(claims, separators=(",", ":")).encode())
    signed = PREFIX + payload
    signature = signature_for(root, signed, create=True)
    return signed + "." + encode(signature), claims


def revoked(root):
    try:
        values = json.loads(local_path(root, REVOKED).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(values, dict) or any(not re.fullmatch(JTI_PATTERN, jti) for jti in values):
        raise ValueError("invalid delegation revocation store")
    return values


def verify(root, token, *, now=None):
    try:
        if not isinstance(token, str) or not token.startswith(PREFIX) or len(token) > 4096:
            raise ValueError("invalid token")
        signed, signature = token.split(".")
        expected = signature_for(root, signed, create=False)
        if not hmac.compare_digest(decode(signature), expected):
            raise ValueError("invalid signature")
        claims = json.loads(decode(signed.removeprefix(PREFIX)))
        if not isinstance(claims, dict):
            raise ValueError("invalid claims")
        validate_scope(claims["worker"], claims["project"], claims["task_id"])
        iat, exp = claims["iat"], claims["exp"]
        current = time.time() if now is None else now
        if (type(iat) is not int or type(exp) is not int or not iat <= current < exp
                or not 60 <= exp - iat <= 240 * 60 or claims["max_sensitivity"] not in LEVELS
                or claims["write_mode"] != "none" or not isinstance(claims["parent"], str) or not claims["parent"]
                or not re.fullmatch(JTI_PATTERN, claims["jti"]) or claims["jti"] in revoked(root)):
            raise ValueError("invalid claims")
        return claims
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        raise DelegationError("DELEGATION_TOKEN_INVALID", "Invalid, expired or revoked delegation token") from None


def revoke(root, identifier, reason=""):
    jti = verify(root, identifier)["jti"] if identifier.startswith(PREFIX) else identifier
    if not re.fullmatch(JTI_PATTERN, jti):
        raise ValueError("invalid delegation jti")
    with vault_lock(root):
        values = revoked(root)
        values[jti] = {"revoked_at": int(time.time()), "reason": reason}
        private_write(local_path(root, REVOKED), json.dumps(values) + "\n")
    return {"jti": jti, "revoked": True}


@contextmanager
def bind(root, args, *, read, can_register=None):
    from memory_projects import normalize
    claims = active.get()
    register = (can_register and claims is None and "delegation_token" not in args
                and args.get("cwd") and not args.get("strict_read") and can_register())
    args = normalize(root, args, register=bool(register))
    if "delegation_token" in args:
        verified = verify(root, args["delegation_token"])
        if claims is not None and claims != verified:
            raise read_only()
        claims = verified
    if claims is None:
        yield args
        return
    if not read:
        raise read_only()
    if claims["project"] and args.get("project") not in (None, "", claims["project"]):
        raise read_only()
    scoped = {**args, "agent": claims["parent"]}
    scoped.pop("delegation_token", None)
    state = active.set(claims)
    try:
        yield scoped
    finally:
        active.reset(state)


def guarded(root, *, read, can_register=None):
    def decorate(function):
        @wraps(function)
        def wrapped(args, *rest, **kwargs):
            with bind(root(), args, read=read, can_register=can_register) as scoped:
                return function(scoped, *rest, **kwargs)
        return wrapped
    return decorate
