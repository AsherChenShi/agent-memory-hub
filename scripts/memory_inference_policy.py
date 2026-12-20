"""A per-vault switch that stops the three built-in model adapters. Never initiates network access."""
from pathlib import Path


def client_only(root):
    try:
        (Path(root)/"indexes/vectors/client-only.local").lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True
