#!/usr/bin/env python3
"""Create the local vault layout without copying or overwriting user data."""
from pathlib import Path
import sys

RUNTIME_DIRS = (
    "profile", "projects", "captures/inbox", "wiki/concepts", "wiki/decisions",
    "wiki/entities", "wiki/nodes", "wiki/pitfalls", "wiki/preferences",
    "wiki/project-rules", "wiki/runbooks", "wiki/syntheses",
    "inbox/needs-review", "inbox/proposals", "inbox/rejected",
    "sources/conversations", "sources/docs", "sources/papers", "sources/web",
    "indexes/vectors", "logs", "reports/sessions", "reports/sprouts", "writing/drafts",
)


def initialize(root):
    for directory in RUNTIME_DIRS:
        current = root
        for part in Path(directory).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError(f"runtime directory is a symlink: {current}")
        current.mkdir(mode=0o700, parents=True, exist_ok=True)


if __name__ == "__main__":
    try:
        initialize(Path(__file__).resolve().parents[1])
    except (OSError, ValueError) as error:
        sys.exit(str(error))
