"""Do not invoke local workers when a vault has opted into client-only inference."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from memory_embeddings import LocalEmbedder
from memory_nli import LocalNLI
from memory_reranker import LocalReranker


class ClientOnly(unittest.TestCase):
    def test_switch_applies_to_cached_objects_and_denies_before_worker_start(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            scorer=Mock()
            nli=LocalNLI(root=root,scorer=scorer)
            rank=LocalReranker(root=root,scorer=scorer)
            embed=LocalEmbedder(root)
            marker=root/"indexes/vectors/client-only.local"
            marker.parent.mkdir(parents=True)
            self.assertTrue(nli.available() and rank.available())
            marker.touch()
            with patch.object(embed,"paths",side_effect=AssertionError("unexpected model access")):
                self.assertIsNone(embed.embed(["sample"],"query"))
            self.assertIsNone(nli.score_pairs([("a","b")]))
            self.assertIsNone(rank.score_pairs("a",["b"]))
            scorer.assert_not_called()
            marker.rename(marker.with_suffix(".inactive"))
            self.assertTrue(nli.available() and rank.available())

    def test_broken_marker_link_and_io_errors_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            marker=root/"indexes/vectors/client-only.local"
            marker.parent.mkdir(parents=True)
            marker.symlink_to(root/"missing")
            nli=LocalNLI(root=root,scorer=Mock())
            self.assertFalse(nli.available())
            with patch.object(Path,"lstat",side_effect=PermissionError):
                self.assertFalse(nli.available())
