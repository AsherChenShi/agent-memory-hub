#!/usr/bin/env bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd "$repo"
version=${1:-}
ref=${2:-HEAD}
destination=${3:-"$repo/dist"}
if [[ ! $version =~ ^v[0-9]+\.[0-9]+\.[0-9]+([.-][a-zA-Z0-9.-]+)?$ || $# -gt 3 ]]; then
  echo "Usage: $0 vX.Y.Z [git-ref] [output-directory]" >&2
  exit 2
fi
commit=$(git rev-parse --verify --end-of-options "$ref^{commit}")
name=agent-memory-hub-$version
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

git archive --format=tar --prefix="$name/" "$commit" >"$scratch/source.tar"
# Inspect the actual archive, independent of the working tree.
tar -xf "$scratch/source.tar" -C "$scratch"
snapshot="$scratch/$name"
(
  cd "$snapshot"
  # The archive contains no .git, so provide its paths directly.
  if [[ ! -f scripts/check_public_release.py || ! -f public-templates.json ]]; then
    echo 'Select a reviewed commit from the public distribution repository.' >&2
    exit 1
  fi
  python3 scripts/check_public_release.py --snapshot
  find . -type f -print0 | xargs -0 python3 scripts/secret_scan.py --quiet
)
gzip -n -c "$scratch/source.tar" >"$scratch/$name.tar.gz"
git archive --format=zip --prefix="$name/" -o "$scratch/$name.zip" "$commit"
mkdir -p -- "$destination"
for extension in tar.gz zip; do
  mv -- "$scratch/$name.$extension" "$destination/$name.$extension"
  printf '%s\n' "$destination/$name.$extension"
done
