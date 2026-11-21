from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import test_memory_foundation as foundation
sys.path.insert(0,str(foundation.ROOT/'scripts'))
import memory_startup as startup

class StartupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.body=(foundation.ROOT/'docs/startup/codex.md').read_text()
        (self.root/'docs/startup').mkdir(parents=True)
        (self.root/'docs/startup/codex.md').write_text(self.body)
        (self.root/'exports/codex').mkdir(parents=True)
        (self.root/'exports/codex/AGENTS.md').write_text(startup.render(self.body))
        self.target=self.root/'client/AGENTS.md'
        self.target.parent.mkdir()

    def test_legacy_migration_preserves_all_other_rule_bytes_and_is_idempotent(self):
        suffix='\n<!-- thinking-guide:start -->\n我的规则\n<!-- thinking-guide:end -->\n'
        self.target.write_text(self.body+suffix)
        result=startup.sync(self.root,self.target)
        self.assertTrue(result['ok'])
        self.assertEqual(self.target.read_text(),startup.render(self.body)+suffix)
        self.assertFalse(startup.sync(self.root,self.target)['changed'])

    def test_owned_section_updates_without_changing_prefix_or_suffix(self):
        before='Personal rules\n\n'+startup.render('old body')+'\nCoding rules\n'
        self.target.write_text(before)
        startup.sync(self.root,self.target)
        self.assertEqual(self.target.read_text(),'Personal rules\n\n'+startup.render(self.body)+'\nCoding rules\n')

    def test_check_rejects_missing_corrupt_duplicate_and_misordered_sections(self):
        for text in ('other rules',startup.render(self.body.replace('memory.context_pack','missing')),
                     startup.render(self.body)*2,startup.END+'\n'+startup.START+'\n',startup.START+'\n'):
            with self.subTest(text=text[:30]):
                self.target.write_text(text)
                self.assertFalse(startup.check(self.root,self.target)['ok'])

    def test_unmanaged_rules_are_allowed_but_export_drift_is_still_rejected(self):
        self.target.write_text('other rules\n'+startup.render(self.body)+'extra rules\n')
        self.assertTrue(startup.check(self.root,self.target)['ok'])
        (self.root/'exports/codex/AGENTS.md').write_text('wrong export')
        self.assertFalse(startup.check(self.root,self.target)['ok'])

    def test_ambiguous_legacy_and_symlinks_are_not_overwritten(self):
        self.target.write_text('## Shared Memory\nUnknown old instructions\n')
        before=self.target.read_text()
        with self.assertRaises(ValueError):startup.sync(self.root,self.target)
        self.assertEqual(self.target.read_text(),before)
        self.target.unlink();destination=self.root/'other';destination.write_text('protected')
        self.target.symlink_to(destination)
        with self.assertRaises(ValueError):startup.sync(self.root,self.target)
        self.assertEqual(destination.read_text(),'protected')

if __name__=='__main__':unittest.main()
