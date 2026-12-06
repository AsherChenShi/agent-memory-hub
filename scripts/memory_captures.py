"""File operations shared by the phone gateway and the capture processor."""

from contextlib import contextmanager
import memory_filelock as fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.parse


@contextmanager
def capture_lock(path: Path, *, blocking: bool = True):
    path = path.with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def write_record(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def capture_records(inbox: Path):
    for path in sorted(inbox.glob("cap_*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            yield path, record


def canonical_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return url
    if not host or parsed.username or parsed.password:
        return url
    if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}:
        status = re.fullmatch(r"/(?:[^/]+|i/web)/status/(\d+)/?", parsed.path)
        if status:
            return f"https://x.com/i/status/{status[1]}"
    query = [
        (key, value) for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid"}
    ]
    if host == "mp.weixin.qq.com" and (parsed.path.startswith("/s/") or
            {"__biz", "mid", "idx"}.issubset(dict(query))):
        query = [(key, value) for key, value in query if key in {"__biz", "mid", "idx", "sn"}]
    netloc = host if ":" not in host else f"[{host}]"
    if port is not None and (parsed.scheme, port) not in {("http", 80), ("https", 443)}:
        netloc += f":{port}"
    fragment = parsed.fragment if parsed.fragment.startswith(("/", "!")) else ""
    return urllib.parse.urlunsplit(
        (parsed.scheme, netloc, parsed.path or "/", urllib.parse.urlencode(query), fragment)
    )


def redact_url_secrets(url: str) -> str:
    if not url:
        return url
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return "[invalid URL]"
    if parsed.username or parsed.password:
        return "[URL with credentials]"
    if not parsed.query:
        return url
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    sensitive_key = re.compile(
        r"(access[_-]?token|auth|captcha[_-]?token|cookie|key|password|poc[_-]?token|secret|session|signature|ticket|token)",
        flags=re.IGNORECASE,
    )
    redacted = [(key, value) for key, value in pairs if not sensitive_key.search(key)]
    if len(redacted) != len(pairs):
        redacted.append(("redacted", "1"))
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(redacted), parsed.fragment)
    )


def redact_urls_in_text(text: str) -> str:
    return re.sub(r"https?://[^\s<>'\")]+", lambda match: redact_url_secrets(match[0]), text or "")
