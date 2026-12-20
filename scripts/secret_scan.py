#!/usr/bin/env python3
"""Secret scanner for the personal Agent Memory vault.

Used by:
  - .git/hooks/pre-commit  to block commits that contain likely secrets
  - bin/agent-memory-mcp   to lint memory body during indexing
  - agent-memory-cli       to lint exports before publishing

Detection layers (any single hit = finding):

  1. Known-prefix regex:    sk-..., ghp_..., xoxb-..., AKIA..., AIA..., etc.
  2. Assignment patterns:   key="...", token: '...', password = "..."
  3. High-entropy strings:  base64/hex of length >= 24 with Shannon entropy >= 4.5

The scanner runs on EVERY file regardless of any `sensitivity:` label. A
`sensitivity: secret` memory is expected to hold only a reference (a Keychain
service/account), never a secret value — so it must still scan clean. The
label controls indexing (body kept out of SQLite/FTS); it does not permit a
real secret value to live in the repo.

Exit codes:
  0  no findings
  1  findings printed to stderr
  2  usage error
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Detection rules
# ---------------------------------------------------------------------------

# Known prefix patterns. Each entry: (name, compiled_regex).
# Patterns deliberately conservative — we want low false-positive rate on a
# personal vault that contains tons of code-looking strings.
PREFIX_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("anthropic_api_key", re.compile(r"sk-ant-(?:api03-)?[A-Za-z0-9_\-]{60,}")),
    ("openai_api_key", re.compile(r"sk-(?:proj-)?[A-Za-z0-9]{20,}")),
    ("github_pat", re.compile(r"ghp_[A-Za-z0-9]{30,}")),
    ("github_oauth", re.compile(r"gho_[A-Za-z0-9]{30,}")),
    ("github_app", re.compile(r"(?:ghu|ghs|ghr)_[A-Za-z0-9]{30,}")),
    ("slack_bot", re.compile(r"xoxb-[A-Za-z0-9\-]{20,}")),
    ("slack_user", re.compile(r"xoxp-[A-Za-z0-9\-]{20,}")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("stripe_live", re.compile(r"sk_live_[A-Za-z0-9]{24,}")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("telegram_bot", re.compile(r"\b\d{8,12}:[A-Za-z0-9_\-]{30,}\b")),
]

# Assignment patterns: identifier that looks secret-ish, then = or :, then value
# of length >= 16. Quoted values only — bare words are too noisy.
ASSIGN_KEY_RE = re.compile(
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|pwd|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|auth[_-]?token|bearer)\b"
)
ASSIGN_VALUE_RE = re.compile(
    r"""(?:[=:]\s*)             # = or :, optional space
        (['"])                  # opening quote
        ([A-Za-z0-9+/=_\-]{16,}) # value (typical secret charset)
        \1                      # closing same-type quote
    """,
    re.VERBOSE,
)

# Only complete timestamped references, never arbitrary prefix matches or bearer tickets.
AMH_REFERENCE = re.compile(r"(?:prop|src|pack|rc)_[0-9]{8}T[0-9]{6}_[0-9a-f]{8,32}")

# High-entropy candidates: long contiguous base64/hex
HIGH_ENTROPY_CANDIDATE = re.compile(r"[A-Za-z0-9+/=_\-]{24,}")
ENTROPY_THRESHOLD = 4.5
ENTROPY_MIN_LEN = 24

# Allow-list: substrings that, if present in the candidate, mark it as safe.
# Hash prefixes, well-known constants, example placeholders, etc.
ALLOWLIST_SUBSTRINGS = [
    "EXAMPLE", "example", "placeholder", "REDACTED", "redacted",
    "XXXX", "xxxx", "your-", "YOUR-", "YOUR_", "your_",
    "sample", "SAMPLE", "demo-", "DEMO-",
    "sha256:", "md5:", "0000000000",
    "node_modules", "ANTHROPIC_API_KEY",  # env var name, not a value
]

# Public share-link path formats whose slug is inherently high-entropy but is
# NOT a secret (no access control — it's the article's public permalink).
# Scoped narrowly to the exact known domain/path prefix so it can't be used to
# smuggle a real secret past layer 3 on an unrelated line.
PUBLIC_URL_SLUG_CONTEXTS = [
    re.compile(r"mp\.weixin\.qq\.com/s/"),
    # Twitter/X status permalinks: the numeric tweet id is public and long
    # enough to read as high-entropy, but it's a public identifier, not a
    # secret.
    re.compile(r"(?:x|twitter)\.com/[^/\s]+/status/\d+"),
]

# Files that should never be scanned (binaries, indexes, audit logs).
SKIP_DIR_NAMES = {".git", "indexes", "logs", "node_modules", "__pycache__", ".venv"}
SKIP_FILE_SUFFIXES = {".sqlite", ".sqlite-shm", ".sqlite-wal", ".ndjson",
                      ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz",
                      ".tar", ".whl", ".pyc"}


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def shannon_entropy(s: str) -> float:
    """Shannon entropy of a string, in bits per symbol."""
    if not s:
        return 0.0
    counts = Counter(s)
    length = len(s)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def is_allowlisted(value: str) -> bool:
    lowered = value.lower()
    return any(needle.lower() in lowered for needle in ALLOWLIST_SUBSTRINGS)


def scan_text(text: str, source: str = "<text>", *, include_entropy: bool = True) -> List[dict]:
    """Scan text for secret indicators. Returns list of findings.

    Runs on every file regardless of any `sensitivity:` label — a
    `sensitivity: secret` memory must hold only a reference, never a real
    secret value, so it should still scan clean.
    """
    findings: List[dict] = []

    lines = text.splitlines()

    # Layer 1: known prefixes
    for line_no, line in enumerate(lines, 1):
        for name, pattern in PREFIX_PATTERNS:
            for match in pattern.finditer(line):
                value = match.group(0)
                if is_allowlisted(value):
                    continue
                findings.append({
                    "source": source,
                    "line": line_no,
                    "rule": f"prefix:{name}",
                    "snippet": _redact(value),
                })

    # Layer 2: assignment patterns
    for line_no, line in enumerate(lines, 1):
        if not ASSIGN_KEY_RE.search(line):
            continue
        for m in ASSIGN_VALUE_RE.finditer(line):
            value = m.group(2)
            if AMH_REFERENCE.fullmatch(value) or is_allowlisted(value):
                continue
            if shannon_entropy(value) < 3.5:
                continue  # likely a placeholder/word
            findings.append({
                "source": source,
                "line": line_no,
                "rule": "assignment",
                "snippet": _redact(value),
            })

    # Layer 3: high-entropy strings (most false-positive prone — last)
    if not include_entropy:
        return findings
    for line_no, line in enumerate(lines, 1):
        for m in HIGH_ENTROPY_CANDIDATE.finditer(line):
            value = m.group(0)
            if len(value) < ENTROPY_MIN_LEN:
                continue
            if is_allowlisted(value):
                continue
            if any(ctx.search(line) for ctx in PUBLIC_URL_SLUG_CONTEXTS):
                continue
            if shannon_entropy(value) < ENTROPY_THRESHOLD:
                continue
            # Don't double-report a value already caught by prefix/assignment
            if any(f["snippet"] == _redact(value) and f["line"] == line_no for f in findings):
                continue
            findings.append({
                "source": source,
                "line": line_no,
                "rule": "high_entropy",
                "snippet": _redact(value),
            })

    return findings


def _redact(value: str) -> str:
    """Show first/last 4 chars only — never echo full secret to console."""
    if len(value) <= 12:
        return value[:2] + "***" + value[-2:]
    return value[:4] + "***" + value[-4:]


# ---------------------------------------------------------------------------
# File iteration
# ---------------------------------------------------------------------------


def iter_paths(roots: Iterable[Path]) -> Iterable[Path]:
    for root in roots:
        if root.is_file():
            yield root
            continue
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            if path.suffix.lower() in SKIP_FILE_SUFFIXES:
                continue
            yield path


def scan_file(path: Path) -> List[dict]:
    # Path-rule layer: age-encrypted secret migration bundles must never be
    # committed. They are binary/encrypted, so content scanning would skip
    # them (UnicodeDecodeError below). Flag them by suffix instead. See
    # design doc §12.1.
    if path.suffix.lower() == ".age":
        return [{
            "source": str(path),
            "line": 0,
            "rule": "path:age_bundle",
            "snippet": "(encrypted migration bundle must not be tracked)",
        }]
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return []  # binary file, skip
    except OSError:
        return []
    return scan_text(text, source=str(path))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="secret_scan",
        description="Detect likely secrets in vault files.",
    )
    parser.add_argument("paths", nargs="*", type=Path,
                        help="Files or directories to scan. Default: stdin.")
    parser.add_argument("--stdin-name", default="<stdin>",
                        help="Label used when reading from stdin.")
    parser.add_argument("--format", choices=("human", "json"), default="human")
    parser.add_argument("--quiet", action="store_true",
                        help="Suppress 'clean' message on success.")
    args = parser.parse_args(argv)

    findings: List[dict] = []
    if args.paths:
        for path in iter_paths(args.paths):
            findings.extend(scan_file(path))
    else:
        text = sys.stdin.read()
        findings.extend(scan_text(text, source=args.stdin_name))

    if not findings:
        if not args.quiet:
            print("secret_scan: clean", file=sys.stderr)
        return 0

    if args.format == "json":
        import json
        json.dump({"findings": findings}, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        print(f"secret_scan: {len(findings)} findings", file=sys.stderr)
        for f in findings:
            print(f"  {f['source']}:{f['line']}  [{f['rule']}]  {f['snippet']}",
                  file=sys.stderr)
        print("", file=sys.stderr)
        print("If a finding is a false positive, add a substring to "
              "ALLOWLIST_SUBSTRINGS in scripts/secret_scan.py and explain in "
              "the commit message.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
