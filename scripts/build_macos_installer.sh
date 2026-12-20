#!/usr/bin/env bash
set -euo pipefail

scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
destination=${1:-"$scripts/../dist"}
version=${2:-v$(cat "$scripts/../VERSION")}
[[ $version =~ ^v[0-9]+\.[0-9]+\.[0-9]+([.-][a-zA-Z0-9.-]+)?$ ]] || exit 2
mkdir -p -- "$destination"
sed "s/^version=v[0-9].*$/version=$version/" "$scripts/Install-Agent-Memory-Hub.command" >"$destination/Install-Agent-Memory-Hub.command"
chmod 0755 "$destination/Install-Agent-Memory-Hub.command"
python3 - "$scripts/macos-install-readme.txt" "$destination" <<'PY'
from pathlib import Path
from stat import S_IFREG
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

readme, destination = map(Path, sys.argv[1:])
with ZipFile(destination / "Install-Agent-Memory-Hub-macOS.zip", "w") as archive:
    for name, path, mode in (
        ("Install-Agent-Memory-Hub.command", destination / "Install-Agent-Memory-Hub.command", 0o755),
        ("双击安装说明.txt", readme, 0o644),
    ):
        entry = ZipInfo(name)
        entry.create_system = 3
        entry.external_attr = (S_IFREG | mode) << 16
        archive.writestr(entry, path.read_bytes(), compress_type=ZIP_DEFLATED)
PY
