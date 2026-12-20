#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --help || ${1:-} == -h ]]; then
  printf '%s\n' 'Usage: [AGENT_MEMORY_HOME=/path/to/hub] ./install.sh' \
    'Requires Python 3.9+ with SQLite FTS5. Piped installs also require Git.'
  exit 0
fi
if [[ $# -ne 0 ]]; then
  echo 'Unknown option. Run ./install.sh --help.' >&2
  exit 2
fi
if ! command -v python3 >/dev/null; then
  echo 'Install Python 3.9 or newer with SQLite FTS5, then retry.' >&2
  exit 1
fi

source_dir=
if [[ -n ${BASH_SOURCE[0]:-} && -f ${BASH_SOURCE[0]} ]]; then
  source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
fi

python3 - "$source_dir" <<'PY'
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile

URL = "https://github.com/AsherChenShi/agent-memory-hub.git"
MARKER = ".amh-install"
SOURCE_DIRS = ("agents", "bin", "docs", "exports", "gateway", "integrations", "packs",
               "policies", "scripts", "secrets", "web")
ROOT_FILES = ("VERSION", ".gitignore", "AGENTS.md", "LICENSE", "LICENSE-COMMERCIAL.md",
              "README.md", "README.zh-CN.md", "install.sh")


def call(root, executable, *args):
    subprocess.run([sys.executable, str(root / "bin" / executable), *args],
                   check=True, cwd=root)


def initialize(root):
    subprocess.run([sys.executable, str(root / "scripts/initialize_layout.py")],
                   cwd=root, check=True)
    call(root, "agent-memory-mcp", "index")


def install(source, target):
    inside_checkout = source and (source / ".git").exists() and source == target
    if target.is_symlink():
        raise ValueError(f"choose a real directory instead of the symlink {target}")
    if inside_checkout or (target / MARKER).is_file():
        print(f"Using existing installation at {target}. Existing files are kept.", flush=True)
        initialize(target)
        return
    if target.exists():
        raise ValueError(f"{target} already exists. Choose another AGENT_MEMORY_HOME, "
                         "or run install.sh from inside your Git checkout.")
    if source == target:
        raise ValueError("choose an installation directory outside the extracted package")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".amh-install-", dir=target.parent) as temp:
        stage = Path(temp) / "hub"
        if source:
            stage.mkdir(mode=0o700)
            for name in SOURCE_DIRS:
                shutil.copytree(source / name, stage / name,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc",
                                                              "trusted-users.local.yaml"))
            for name in ROOT_FILES:
                if (source / name).is_file():
                    shutil.copy2(source / name, stage / name)
        else:
            if shutil.which("git") is None:
                raise ValueError("Git is required for online installation. The archives work offline.")
            subprocess.run(["git", "clone", "--depth", "1", "--branch", "main", URL, str(stage)],
                           check=True)
            stage.chmod(0o700)
        initialize(stage)
        (stage / MARKER).touch()
        # Claim the target exclusively, so a concurrent install cannot replace a directory.
        target.mkdir(mode=0o700)
        try:
            stage.rename(target)
        except OSError:
            target.rmdir()
            raise


def main():
    if sys.version_info < (3, 9):
        raise ValueError("Python 3.9 or newer is required")
    try:
        with sqlite3.connect(":memory:") as conn:
            conn.execute("CREATE VIRTUAL TABLE smoke USING fts5(content)")
    except sqlite3.Error as error:
        raise ValueError("Python's SQLite must support FTS5") from error

    source = Path(sys.argv[1]) if sys.argv[1] else None
    configured = os.environ.get("AGENT_MEMORY_HOME")
    if source and (source / ".git").exists() and not configured:
        target = source
    else:
        target = Path(configured or Path.home() / ".agent-memory-hub").expanduser().absolute()
        target = target.parent.resolve() / target.name
    install(source, target)
    print(f"\nAgent Memory Hub: {target}")
    print("  " + shlex.join(["cd", str(target)]))
    print('  export PATH="$PWD/bin:$PATH"')
    print("  agent-memory-cli doctor --portable")
    print("  agent-memory-cli ui")
    print("  Optional MCP setup: agent-memory-cli init --yes --no-obsidian --agents codex")
    print("  Optional local vectors: see docs/quickstart.md")


try:
    main()
except (OSError, ValueError, subprocess.CalledProcessError) as error:
    sys.exit(f"Installation failed: {error}")
PY
