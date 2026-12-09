#!/usr/bin/env python3
"""Check the community distribution without printing matched private values."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

PRIVATE_ROOTS = {
    '.agents', '.memory_index', 'DESIGN.md', 'captures', 'dist', 'inbox', 'indexes',
    'logs', 'reports', 'sources', 'wiki', 'writing',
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
        if Path(relative).parts[0] in PRIVATE_ROOTS:
            findings.append((relative, 'private-runtime-data'))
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
    parser.add_argument('--snapshot', action='store_true', help='Audit an extracted Git archive')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    deny = json.loads(args.deny_file.read_text(encoding="utf-8")) if args.deny_file else []
    if not isinstance(deny, list) or not all(isinstance(value, str) for value in deny):
        raise SystemExit('Invalid local deny list')
    if args.snapshot:
        paths = sorted(p.relative_to(root).as_posix()
                       for p in root.rglob('*') if p.is_file() or p.is_symlink())
    else:
        raw = subprocess.check_output(
            ['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=root)
        paths = sorted(set(p for p in raw.decode().split('\0') if p))
    manifest = json.loads((root / 'public-templates.json').read_text(encoding="utf-8"))
    findings = check_paths(root, paths, deny) + check_templates(root, manifest, paths)
    for path, rule in findings:
        print('BLOCK ' + rule + ': ' + path)
    print(('FAIL' if findings else 'PASS') + ' public distribution: ' + str(len(paths)) + ' files inspected')
    return int(bool(findings))


if __name__ == '__main__':
    raise SystemExit(main())
