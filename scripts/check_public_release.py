#!/usr/bin/env python3
"""Check the community distribution without printing matched private values."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

PUBLIC_WIKI = {
    'wiki/nodes/prop_20260620T180920_16130c54.md',
    'wiki/nodes/prop_20260620T202300_c0ebea83.md',
    'wiki/pitfalls/prop_20260620T171436_371cccac.md',
    'wiki/pitfalls/prop_20260620T180915_ea938f35.md',
    'wiki/pitfalls/prop_20260620T205836_1a869eda.md',
    'wiki/runbooks/prop_20260620T210713_9c347c7e.md',
}
HOME_PATH = re.compile(r'/(?:Users|home)/[^/\s\x22\x27`]+')
EMAIL = re.compile(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}')
ALLOWED_BINARY_ASSETS = {
    '.gif': (b'GIF89a', b'GIF87a'),
    '.png': (b'\x89PNG\r\n\x1a\n',),
}


def _is_allowed_binary_asset(relative, path):
    if not relative.startswith('docs/assets/'):
        return False
    headers = ALLOWED_BINARY_ASSETS.get(path.suffix.lower())
    if not headers:
        return False
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    return len(raw) <= 5_000_000 and any(raw.startswith(sig) for sig in headers)


def check_paths(root, paths, deny=()):
    findings = []
    for relative in paths:
        path = root / relative
        if not path.exists():
            continue  # tracked deletion
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            findings.append((relative, 'external-or-symbolic-path'))
            continue
        if relative.startswith(('sources/', 'captures/', 'inbox/', 'reports/', 'logs/', 'indexes/')) and path.name != '.gitkeep':
            findings.append((relative, 'private-runtime-data'))
        if relative.startswith('wiki/') and relative not in PUBLIC_WIKI and path.name != '.gitkeep':
            findings.append((relative, 'unreviewed-memory'))
        if relative.startswith('projects/') and not relative.startswith(('projects/example-project/', 'projects/agent-memory-hub/')):
            findings.append((relative, 'personal-project'))
        if _is_allowed_binary_asset(relative, path):
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            findings.append((relative, 'uninspectable-file'))
            continue
        if HOME_PATH.search(text):
            findings.append((relative, 'absolute-home-path'))
        if any(not m.group().endswith(('@example.com', '.test', '@users.noreply.github.com')) for m in EMAIL.finditer(text)):
            findings.append((relative, 'nonexample-email'))
        if relative.startswith('profile/') and '> Template' not in text:
            findings.append((relative, 'personal-profile'))
        if any(value and value.casefold() in text.casefold() for value in deny):
            findings.append((relative, 'private-deny-list'))
    return findings


def check_templates(root, manifest, paths=()):
    findings = [
        (relative, 'unpinned-public-template')
        for relative in paths
        if (relative == 'agents/registry.md' or relative.startswith('exports/'))
        and relative not in manifest and (root / relative).exists()
    ]
    for relative, expected in manifest.items():
        path = root / relative
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            findings.append((relative, 'changed-public-template'))
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--deny-file', type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    deny = json.loads(args.deny_file.read_text()) if args.deny_file else []
    if not isinstance(deny, list) or not all(isinstance(value, str) for value in deny):
        raise SystemExit('Invalid local deny list')
    raw = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=root)
    paths = sorted(set(p for p in raw.decode().split('\0') if p))
    manifest = json.loads((root / 'public-templates.json').read_text())
    findings = check_paths(root, paths, deny) + check_templates(root, manifest, paths)
    for path, rule in findings:
        print('BLOCK ' + rule + ': ' + path)
    print(('FAIL' if findings else 'PASS') + ' public distribution: ' + str(len(paths)) + ' files inspected')
    return int(bool(findings))


if __name__ == '__main__':
    raise SystemExit(main())
