import argparse
from collections import OrderedDict
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

from test_memory_foundation import ROOT, load

sys.path.insert(0, str(ROOT / "scripts"))
import memory_conflicts
import memory_embeddings
import memory_web
from memory_episodes import digest
from memory_review import rank_similar
from memory_similarity import ContentSimilarity, cleaned_text


def card(ident, title, text, *, project="", status="active"):
    folder = "wiki/preferences" if status == "active" else "inbox/proposals"
    body = f"""# {title}

## Summary
{text}

## Detail
{text}

## Provenance
- Proposed by `codex` from a session task.

## Review
- Approve: `agent-memory-cli proposals approve prop_{ident}`
- Reject: `agent-memory-cli proposals reject prop_{ident} --reason ...`
"""
    return dict(id=ident, path=f"{folder}/{ident}.md", title=title, body=body, type="preference",
                status=status, scope="global", project=project, sensitivity="project-public",
                proposed_by="codex", updated_at="2026-01-01")


class SimilarMemoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def test_web_and_cli_match_only_substantive_mixed_language_content(self):
        mcp = load("similarity_mcp", ROOT / "bin/agent-memory-mcp")
        mcp.ROOT = self.root
        mcp.DB_PATH = self.root / "indexes/memory.sqlite"
        mcp.SOURCE_INDEX_PATH = self.root / "indexes/source-index.json"
        for name in ("agent-permissions.yaml", "sensitivity-policy.yaml", "export-rules.yaml"):
            target = self.root / "policies" / name
            target.parent.mkdir(exist_ok=True)
            target.write_bytes((ROOT / "policies" / name).read_bytes())

        finance = card("finance", "硬科技公司研究：订单兑现与期后财务核验",
                       "独立检查订单兑现，核对收入确认、回款、现金流和股本。",
                       project="investment", status="proposed")
        routing = card("routing", "Antigravity Carbon 启用 Super-Agent 主从编排",
                       "Super-Agent 主从编排使用 Router-Worker，Carbon 向 Codex CLI 派活并独立验收。")
        fallback = card("fallback", "Super-Agent 主从编排额度降级策略",
                        "Super-Agent 主从编排耗尽 Carbon 额度后切换 Router-Worker，恢复 Codex CLI 派活。",
                        status="proposed")
        git = card("git", "独立审阅和验收后直接本地 git commit",
                   "本地 Git 仓库通过代码审阅和测试后执行 git commit，避免主动推送。")
        foreign = card("foreign", finance["title"], "核对收入确认、回款、现金流和股本。", project="other")
        inaccessible = card("restricted", fallback["title"], "Super-Agent 主从编排额度降级。")
        inaccessible["agent_visibility"] = {"codex": False}
        for item in (finance, routing, fallback, git, foreign, inaccessible):
            path = self.root / item["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(mcp.markdown_with_frontmatter(
                {k: v for k, v in item.items() if k not in {"path", "body"}}, item["body"]), encoding="utf-8")

        snapshot = memory_web.Console(self.root, mcp).bootstrap()
        self.assertEqual({}, snapshot["section_errors"])
        cli = load("similarity_cli", ROOT / "bin/agent-memory-cli")
        cli.ROOT = self.root
        cli._mcp = lambda: mcp
        outputs = []
        cli._print = outputs.append
        cli.proposals_list(argparse.Namespace(project=None, type=None, no_similar=False))
        expected = {"finance": [], "fallback": ["routing"]}
        for result in (snapshot, outputs[0]):
            self.assertEqual(expected, {item["id"]: [peer["id"] for peer in item["similar"]]
                                        for item in result["proposals"]})

    def test_metadata_template_and_generic_words_cannot_admit_a_match(self):
        source = card("draft", "期后股本与现金流", "独立执行并核验客户订单。", project="unknown")
        other = card("active", "Agent 路由规则", "独立执行并核验模型切换。", project="unknown")
        source["review_scope"] = other["review_scope"] = {"subject": "explicit.subject"}
        self.assertEqual([], rank_similar([other], source))
        match, = rank_similar([other], source, include_subject=True)
        self.assertEqual(["subject"], match["signals"])
        multilingual = card("peer", "期后股本与现金流风险", "逐项复核期后股本与现金流。", project="")
        self.assertEqual(["peer"], [item["id"] for item in rank_similar([multilingual], source)])
        self.assertEqual("主题（见财报）", cleaned_text(
            "---\ntype: preference\nproject: unknown\n---\n## Summary\n主题（见[财报](../wiki/x.md)）\n"
            "## Detail\n主题（见财报）\n`agent-memory-cli proposals approve <id>`\n## Review\n噪音"))

    def test_owner_review_combines_authored_focus_and_eligible_references(self):
        finance = card("finance", "硬科技公司研究：订单兑现与期后财务核验",
                       "依据[白名单](../../wiki/preferences/watchlist.md#流程)核对现金和订单。",
                       project="研发知识库", status="proposed")
        watchlist = card("watchlist", "公司白名单", "订单、财报与估值。", project="研发知识库")
        routing = card("routing", "Super-Agent 主从编排", "核验通过后执行 Git commit。")
        git = card("git", "本地 Git commit 与测试", "检查验证结果和实际交付。")
        compare = ContentSimilarity([finance, watchlist, routing, git], review=True)
        for outside in (routing, git):
            self.assertEqual(0, compare.review_score(finance["path"], outside["path"]))
        match, = rank_similar([routing, git, watchlist], finance, review=True)
        self.assertEqual("watchlist", match["id"])
        self.assertIn("reference", match["signals"])
        self.assertEqual([], rank_similar([watchlist], {**finance, "body":
            "Unrelated.\n## Provenance\n[白名单](../../wiki/preferences/watchlist.md)"}, review=True))

    def test_pending_topic_requires_corroboration_and_compatible_projects(self):
        text = "IAM 企业身份联邦和工作负载身份治理，涵盖服务账户与身份提供者。"
        first = card("first", "企业 IAM 调研", text, project="identity", status="proposed")
        second = card("second", "Google IAM 联邦", text, project="identity", status="proposed")
        other = {**second, "project": "website"}
        generic = card("generic", "企业 IAM 调研：证据边界", "学校社群活动的公开页面。", project="identity")
        self.assertEqual(["second"], [x["id"] for x in rank_similar(
            [first, other, second], first, review=True, pending=True)])
        self.assertEqual([], rank_similar([generic], second, review=True, pending=True))

    def test_governance_requires_content_before_embedding_and_keeps_explicit_relations(self):
        draft = card("draft", "审核流程", "复核硬科技公司期后财务数据。", status="proposed")
        unrelated = card("unrelated", "审核流程", "路由 Carbon 模型并派发 Worker。")
        declared = card("declared", "旧财务判断替代记录", "归档历史证据。") | {"supersedes": ["draft"]}
        old = card("old", "Deployment alerts policy", "Deployment alerts 禁止并行发送。")
        new = card("new", "Deployment alerts policy", "Deployment alerts 允许并行发送。")
        foreign = card("foreign", old["title"], "Deployment alerts 允许并行发送。", project="different")
        old["project"] = new["project"] = "deployment"
        items = [draft, unrelated, declared, old, new, foreign]
        for item in items:
            item["content_hash"] = digest(item["body"])
            item["file_hash"] = digest(item["path"] + item["body"])
        similarity = Mock(return_value=.99)
        groups = memory_conflicts.governance_groups(self.root, items, similarity)
        self.assertEqual({"policy_conflict": {"old", "new"}, "inbox_redundant": {"draft", "declared"}},
                         {group["type"]: {item["id"] for item in group["items"]} for group in groups})
        similarity.assert_called_once_with(old["path"], new["path"])

    def test_embeddings_only_receive_cleaned_authored_passages(self):
        left = card("left", "Super-Agent 主从编排", "分离 Router-Worker。")
        right = card("right", "Super-Agent 主从编排续跑", "分离 Router-Worker 并恢复会话。")
        embedder = Mock(review_cache=OrderedDict())
        embedder.embed.return_value = [[1.0], [1.0]]
        compare = memory_embeddings.review_similarity(embedder, [left, right])
        self.assertEqual(1.0, compare(left["path"], right["path"]))
        embedder.embed.assert_called_once_with([
            "Super-Agent 主从编排\n分离 Router-Worker。",
            "Super-Agent 主从编排续跑\n分离 Router-Worker 并恢复会话。",
        ], "passage")
        self.assertEqual(1.0, compare(right["path"], left["path"]))
        self.assertEqual(1, embedder.embed.call_count)
