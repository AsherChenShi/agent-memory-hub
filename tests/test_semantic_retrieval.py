"""Tests for evidence-backed graph generation and policy-filtered neural recall."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import quote

from test_memory_foundation import ROOT, load
sys.path.insert(0, str(ROOT / "scripts"))
from test_memory_web import WebConsoleTests as WebFixture

import memory_changes
import memory_embeddings
import memory_obsidian
import memory_semantics
from memory_episodes import vault_lock


class FakeEmbedder:
    online = True

    def __init__(self):
        self.passages = []

    def available(self):
        return self.online

    def embed(self, texts, kind):
        if kind == "passage":
            self.passages.extend(texts)
        return [([1.0, 0.0] if kind == "query" or "authorization" in text else [0.0, 1.0])
                + [0.0] * (memory_embeddings.DIMENSIONS - 2) for text in texts]


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.mcp = load("semantic_retrieval_mcp", ROOT / "bin/agent-memory-mcp")
        self.mcp.ROOT = self.root
        self.mcp.DB_PATH = self.root / "indexes/memory.sqlite"
        (self.root / "policies").mkdir()
        shutil.copyfile(ROOT / "policies/agent-permissions.yaml", self.root / "policies/agent-permissions.yaml")
        self.model = FakeEmbedder()
        patcher = patch.object(memory_embeddings, "runtime", return_value=self.model)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, relative, ident, body, **fields):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        metadata = dict(id=ident, title=ident, status="active", type="knowledge_node",
                        scope="global", sensitivity="project-public")
        path.write_text(self.mcp.markdown_with_frontmatter(metadata | fields, body), encoding="utf-8")
        return path

    def search(self, query, **options):
        return self.mcp.search_memories({
            "query": query, "agent": "codex", "status": "active", "record_log": False, "explain": True, **options,
        })

    def test_index_and_graph_keep_card_anchors_and_distinguish_sources(self):
        note = self.write("wiki/nodes/security.md", "security",
                          "# Design\nMCP depends on OAuth.\n人工审批缓解 Prompt Injection。\n"
                          "OAuth replaces API Key.\nMCP does not replace mTLS.\n"
                          "## Details\nImplements MCP.\n~~~\nFTS5 replaces SQLite.\n~~~",
                          project="example-project", tags=["example-project", "proposed"])
        self.write("sources/web/reference.md", "reference", "Model Context Protocol depends on OAuth.",
                   status="captured")
        self.write("wiki/nodes/secret.md", "secret", "Keychain implements WebAuthn.", sensitivity="secret")
        self.write("inbox/proposals/pending.md", "pending", "WebAuthn replaces OAuth.", status="proposed")
        before = note.read_bytes()
        self.mcp.refresh_index()
        with closing(self.mcp.connect_db()) as conn:
            semantics = {row["path"]: json.loads(row["evidence_meta"]) for row in conn.execute(
                "SELECT path, evidence_meta FROM memories")}
        notes = memory_obsidian.vault_notes(self.root, self.mcp)
        graph = memory_obsidian.build_knowledge_graph(
            self.root, self.mcp, notes, memory_obsidian.lineage_data(self.mcp, notes), [],
            indexed_semantics=semantics,
        )
        names = {node["key"]: node["title"] if node["layer"] == "entity" else node["id"]
                 for node in graph["nodes"]}
        concepts = [node["title"] for node in graph["nodes"] if node["layer"] == "entity"]
        self.assertTrue({"MCP", "AI-security", "信息安全", "OAuth 2.0"} <= set(concepts))
        self.assertEqual(concepts.count("AI-security"), 1)
        self.assertNotIn("WebAuthn", concepts)
        self.assertNotIn("FTS5", concepts)
        self.assertNotIn("proposed", concepts)
        edges = {(names[e["from"]], e["relation_type"], names[e["to"]]): e
                 for e in graph["edges"] if e["type"] == "semantic"}
        self.assertIn(("AI-security", "belongs_to", "信息安全"), edges)
        self.assertIn(("人工审批", "mitigates", "Prompt Injection"), edges)
        self.assertIn(("OAuth 2.0", "replaces", "API Key"), edges)
        self.assertNotIn(("MCP", "replaces", "mTLS"), edges)
        self.assertIn(("security", "implements", "MCP"), edges)
        self.assertIn(("MCP", "evidenced_by", "reference"), edges)
        dependency = edges["MCP", "depends_on", "OAuth 2.0"]
        self.assertEqual(dependency["evidence_ids"], ["reference", "security"])
        self.assertIn("security#body-L2", dependency["evidence_refs"])
        self.assertEqual(note.read_bytes(), before)

    def test_propose_approve_reextracts_edited_body_and_preserves_reviewed_assertions(self):
        proposal = self.mcp.propose_write({
            "title": "Fixture protocol", "body": "MCP depends on OAuth.", "project": "AI-security",
            "sensitivity": "project-public",
            "entities": [{"name": "Review vocabulary", "type": "concept"}],
        })
        path = self.root / proposal["path"]
        meta, body = self.mcp.split_frontmatter(path.read_text())
        self.assertIn("depends_on", [edge["relation_type"] for edge in meta["relations"]])
        self.assertFalse(list(self.root.glob("wiki/**/*.md")))
        new_body = body.replace("MCP depends on OAuth.", "MCP depends on mTLS.")
        path.write_text(self.mcp.markdown_with_frontmatter(meta, new_body))
        with vault_lock(self.root):
            result = memory_changes.approve(self.root, self.mcp, path, meta, new_body,
                                            self.root / "wiki/nodes", "test-reviewer")
        approved, _ = self.mcp.split_frontmatter((self.root / result["to"]).read_text())
        self.assertIn("Review vocabulary", [entity["name"] for entity in approved["entities"]])
        self.assertNotIn("OAuth 2.0", [entity["name"] for entity in approved["entities"]])
        dependency = next(edge for edge in approved["relations"] if edge["relation_type"] == "depends_on")
        self.assertEqual(dependency["to"], "mTLS")
        self.assertEqual(dependency["evidence_ids"], [proposal["proposal_id"]])

    def test_cross_language_modes_filters_feedback_and_incremental_build(self):
        self.write("wiki/nodes/a.md", "a", "Delegated authorization limits client permissions.")
        self.write("wiki/nodes/b.md", "b", "Authorization and authorization management.")
        self.write("wiki/nodes/c.md", "c", "Box of pens.")
        self.write("wiki/nodes/no-visibility.md", "hidden", "Delegated authorization.", agent_visibility={"codex": False})
        self.write("wiki/nodes/no-contents.md", "private", "Delegated authorization.", sensitivity="confidential")
        self.write("wiki/nodes/old.md", "old", "Delegated authorization.", valid_until="2000-01-01")
        self.write("wiki/nodes/secret.md", "secret", "Delegated authorization.", sensitivity="secret")
        self.write("inbox/proposals/pending.md", "pending", "Delegated authorization.", status="proposed")
        first = self.mcp.embedding_index(build=True)
        self.assertEqual((first["indexed"], first["eligible"], first["computed"]), (6, 6, 6))
        query = "委托授权"
        self.assertEqual(self.search(query, retrieval="lexical")["items"], [])
        result = self.search(query)
        self.assertEqual([item["id"] for item in result["items"]], ["a", "b"])
        self.assertEqual(result["retrieval"]["mode"], "hybrid")
        self.assertIsNone(result["items"][0]["explanation"]["lexical_rank"])
        fused = self.search("authorization")["items"][0]["explanation"]
        self.assertEqual(fused["lexical_rank"], 1)
        self.assertIn(fused["semantic_rank"], (1, 2))
        self.assertEqual(self.mcp.embedding_index(build=True)["computed"], 0)
        self.write("wiki/nodes/a.md", "a", "Delegated authorization limits client permissions.", tags=["metadata"])
        self.assertEqual(self.mcp.embedding_index(build=True)["computed"], 0)
        self.write("wiki/nodes/a.md", "a", "Box of pens.")
        self.assertEqual(self.mcp.embedding_index(build=True)["computed"], 1)
        self.assertEqual([item["id"] for item in self.search(query)["items"]], ["b"])
        (self.root / "wiki/nodes/b.md").unlink()
        self.assertEqual(self.search(query)["items"], [])
        self.model.online = False
        self.assertEqual(self.search(query)["retrieval"]["mode"], "lexical")
        self.assertGreater(memory_embeddings.fusion(1, 1, 1), memory_embeddings.fusion(1, 1, -1))

    def test_simulated_pack_reuses_vectors_without_embedding_writes(self):
        self.write("wiki/nodes/document.md", "document", "Delegated authorization uses selective access.")
        self.mcp.embedding_index(build=True)
        before = list(self.model.passages)
        args = {"task": "委托授权", "agent": "codex", "record_log": False, "budget_tokens": 6000}
        hybrid = self.mcp.context_pack(args)
        self.assertIn("document", hybrid["source_ids"])
        self.assertEqual(hybrid["retrieval"]["mode"], "hybrid")
        self.assertNotIn("document", self.mcp.context_pack(args | {"retrieval": "lexical"})["source_ids"])
        self.assertEqual(self.model.passages, before)

    def test_connections_reject_negation_and_check_vocabulary(self):
        semantics = memory_semantics.extract({}, "Fixture", "MCP 不依赖 OAuth。\nMCP depends on mTLS.",
                                             Path("wiki/nodes/f.md"), "f")
        self.assertFalse(any(edge["relation_type"] == "depends_on" and edge["to"] == "OAuth 2.0"
                             for edge in semantics["relations"]))


class WebSearchTests(unittest.TestCase):
    # Reuse the HTTP harness without inheriting its other test cases.
    setUp = WebFixture.setUp
    stop_server = WebFixture.stop_server
    write = WebFixture.write
    note = WebFixture.note
    request = WebFixture.request
    ok = WebFixture.ok
    launch = WebFixture.launch

    def test_session_search_with_neural_and_lexical_modes(self):
        self.note("auth", "Delegated authorization uses selective access.")
        query = "/api/search?q=" + quote("委托授权")
        self.assertEqual(self.request(query)[0], 403)
        with patch.object(memory_embeddings, "runtime", return_value=FakeEmbedder()):
            snapshot = self.launch()
            self.assertIn("retrieval", snapshot)
            hybrid = self.ok(query)
            self.assertEqual([item["id"] for item in hybrid["items"]], ["auth"])
            self.assertEqual(hybrid["retrieval"]["mode"], "hybrid")
            self.assertEqual(self.ok(query + "&retrieval=lexical")["items"], [])
            self.assertEqual(self.request(query + "&retrieval=invalid")[0], 400)


# Avoid collecting the imported integration harness in this module.
del WebFixture
