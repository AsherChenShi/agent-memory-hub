"""Stage 1 ranking behavior and endpoint-by-endpoint graph authorization."""
import time

from test_den_ingest_and_dirty import DENFixture

# isort: split
import memory_den as den
import memory_den_query as query
from memory_reranker import LocalReranker


class DENQueryTests(DENFixture):
    def run_query(self, text, **options):
        return query.query(self.conn, self.mcp, text, project="contract", agent="codex", **options)

    def test_quota_fold_explicit_source_and_fallback(self):
        one = self.source("one.md", "# Billing\nInvoice terms and payment date.\n"
                          + "Invoice payment and collection. " * 120
                          + "\n\n# Exceptions\nInvoice waiver requires approval.")
        two = self.source("two.md", "# Credits\nInvoice payment credit applies.")
        three = self.source("three.md", "# Delivery\nInvoice and delivery approval.")
        result = self.run_query("invoice payment approval", reranker=LocalReranker("/missing-den-model"))
        items = result["items"]
        self.assertEqual({item["source_id"] for item in items[:3]}, {one, two, three})
        self.assertEqual({item["section_path"] for item in items if item["source_id"] == one},
                         {"Billing", "Exceptions"})
        single = self.run_query("invoice", source_id=one)
        self.assertTrue(any(len(row["span_ids"]) == 2 for row in single["items"]))
        self.assertGreater(sum(row["section_path"] == "Billing" for row in single["items"]), 1)
        self.assertFalse(result["retrieval"]["reranker"])
        for item in single["items"]:
            self.assertEqual(item["quote_hashes"], [den.compute_quote_hash(ref["text"]) for ref in item["span_refs"]])

    def test_reranker_receives_only_authorized_candidates_and_times_out(self):
        public_a = self.source("a.md", "# Contract\nInvoice goes to accounts.")
        public_b = self.source("b.md", "# Rules\nInvoice reconciliation ends Monday.")
        self.source("private.md", "# Contract\nInvoice private-only marker.", visibility="local-private")
        self.source("future.md", "# Contract\nInvoice future-only marker.", effective_date="2099-01-01")
        calls = []

        def score(question, passages):
            calls.append((question, passages))
            return [float("reconciliation" in row) for row in passages]

        result = self.run_query("invoice", reranker=LocalReranker(scorer=score))
        self.assertEqual([row["source_id"] for row in result["items"]], [public_b, public_a])
        self.assertFalse(any("only marker" in row for row in calls[0][1]))
        self.assertTrue(result["retrieval"]["reranker"])
        self.assertIsNone(LocalReranker(scorer=lambda *_: [float("nan")]).score_pairs("x", ["y"]))
        started = time.monotonic()
        slow = LocalReranker(scorer=lambda *_: time.sleep(.15))
        self.assertIsNone(slow.score_pairs("x", ["y"], timeout_ms=5))
        self.assertLess(time.monotonic() - started, .1)

    def test_recursive_cycle_and_unauthorized_intermediate_and_evidence(self):
        origin = self.source("origin.md", "# Beginning\nQuasar initiation evidence.")
        middle = self.source("middle.md", "# Relay\nInternal bridge text.", visibility="local-private")
        target = self.source("target.md", "# Destination\nVisible endpoint.")
        twin = self.source("twin.md", "# Finishing\nNext visible endpoint.")
        a, b, c, d = (self.spans(sid)[0]["span_id"] for sid in (origin, middle, target, twin))

        def edge(ident, start, finish, quote):
            self.conn.execute("INSERT INTO den_relations (relation_id,project,src_kind,src_id,predicate,"
                              "dst_kind,dst_id,span_id) VALUES (?, 'contract','span',?,?,'span',?,?)",
                              (ident, start, ident, finish, quote))

        with self.conn:
            edge("hidden-intermediate", a, b, a)
            edge("private-path", b, c, c)
            edge("hidden-evidence", a, c, b)
            edge("valid-first", a, c, a)
            edge("valid-second", c, d, c)
            edge("cycle", d, a, d)
        result = self.run_query("Quasar", max_hops=99)
        paths = [[step["predicate"] for step in chain] for chain in result["hop_traces"]]
        self.assertIn(["valid-first", "valid-second"], paths)
        self.assertFalse(any(set(path) & {"cycle", "hidden-intermediate", "hidden-evidence", "private-path"}
                             for path in paths))
        self.assertNotIn("Internal bridge text", str(result))
        self.assertNotIn("valid-second", str(self.run_query("Quasar", max_hops=1)["hop_traces"]))

    def test_compare_amendment_respects_point_in_time_and_relationships(self):
        first = self.source("first.md", "# Fees\nInvoice payable in 30 days.", effective_date="2026-01-01")
        revised = self.source("revised.md", "# Fees\nInvoice payable in 45 days.", effective_date="2026-02-01",
                              supersedes=first, authority_rank=75)
        a, b = (self.spans(sid)[0] for sid in (first, revised))
        relation = {"relation_id": "amend", "src_kind": "span", "src_id": b["span_id"], "predicate": "amends",
                    "dst_kind": "span", "dst_id": a["span_id"], "span_id": b["span_id"], "quote_hash": b["quote_hash"]}
        self.snapshot([], relations=[relation])
        options = {"project": "contract", "agent": "codex"}
        history = query.compare_clauses(self.conn, self.mcp, "Fees", as_of="2026-01-15", **options)
        current = query.compare_clauses(self.conn, self.mcp, "Fees", as_of="2026-02-02", **options)
        self.assertEqual([row["source_id"] for row in history["clauses"]], [first])
        self.assertEqual(history["relations"], [])
        self.assertEqual([row["source_id"] for row in current["clauses"]], [revised, first])
        self.assertEqual([row["predicate"] for row in current["relations"]], ["amends"])
