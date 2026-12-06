from pathlib import Path
import sys
import hashlib
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from check_public_release import check_paths, check_templates


class PublicReleaseTests(unittest.TestCase):
    def check_file(self, relative, text, deny=()):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            return check_paths(root, [relative], deny)

    def test_blocks_personal_home_path(self):
        self.assertEqual(self.check_file('README.md', '/' + 'Users' + '/someone/project'), [('README.md', 'absolute-home-path')])

    def test_blocks_new_memories_and_captured_sources(self):
        for relative, rule in [('wiki/nodes/new.md', 'private-runtime-data'), ('sources/web/article.md', 'private-runtime-data'), ('projects/private/overview.md', 'personal-project')]:
            self.assertIn((relative, rule), self.check_file(relative, 'ordinary text'))

    def test_blocks_runtime_placeholders_and_private_design(self):
        for relative in ('inbox/.gitkeep', 'indexes/vectors/.gitkeep', 'reports/.gitkeep',
                         '.agents/rules/one.md', 'DESIGN.md', 'dist/release.zip'):
            self.assertIn((relative, 'private-runtime-data'), self.check_file(relative, 'placeholder'))

    def test_blocks_profiles_and_real_email(self):
        self.assertIn(('profile/user.md', 'personal-profile'), self.check_file('profile/user.md', 'real profile'))
        self.assertIn(('README.md', 'nonexample-email'), self.check_file('README.md', 'someone' + '@' + 'private.invalid'))

    def test_private_deny_values_are_not_returned(self):
        value = 'private fixture identity'
        findings = self.check_file('README.md', value, [value])
        self.assertEqual(findings, [('README.md', 'private-deny-list')])
        self.assertNotIn(value, repr(findings))

    def test_accepts_generic_template_and_placeholder_paths(self):
        self.assertEqual(self.check_file('profile/user.md', '> Template: <you>'), [])
        self.assertEqual(self.check_file('README.md', '/work/example-project /path/to/repo you@example.com'), [])
        self.assertEqual(self.check_file('README.md', 'https://api.example.com@other.test/v1'), [])

    def test_uninspectable_bytes_are_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'unknown.bin').write_bytes(bytes([255]))
            self.assertEqual(check_paths(root, ['unknown.bin']), [('unknown.bin', 'uninspectable-file')])
            assets = root / 'docs/assets'
            assets.mkdir(parents=True)
            (assets / 'demo.gif').write_bytes(b'GIF89a\x01\x00\x01\x00\x00\x00\x00;')
            self.assertEqual(check_paths(root, ['docs/assets/demo.gif']), [])
            (assets / 'fake.gif').write_bytes(bytes([255, 254, 253]))
            self.assertEqual(check_paths(root, ['docs/assets/fake.gif']), [('docs/assets/fake.gif', 'uninspectable-file')])

    def test_template_edits_are_blocked_even_without_known_identifiers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'template.md'
            path.write_bytes(b'> Template')
            manifest = {'template.md': hashlib.sha256(path.read_bytes()).hexdigest()}
            self.assertEqual(check_templates(root, manifest), [])
            path.write_bytes(b'> Template\nnew personal facts')
            self.assertEqual(check_templates(root, manifest), [('template.md', 'changed-public-template')])
            path.unlink()
            self.assertEqual(check_templates(root, manifest), [('template.md', 'changed-public-template')])

    def test_registry_and_startup_exports_require_manifest_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ['agents/registry.md', 'exports/workbuddy/AGENTS.md']
            contents = b'Reviewed public template'
            for relative in paths:
                path = root / relative
                path.parent.mkdir(parents=True)
                path.write_bytes(contents)
            self.assertEqual(check_templates(root, {}, paths),
                             [(relative, 'unpinned-public-template') for relative in paths])
            manifest = {relative: hashlib.sha256(contents).hexdigest() for relative in paths}
            self.assertEqual(check_templates(root, manifest, paths), [])
