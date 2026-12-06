#!/usr/bin/env python3
"""Compare legacy proposal FTS and advisory recall with synthetic memory pairs."""

from collections import Counter
from contextlib import closing
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import tempfile

from memory_review import active_pool, rank_candidates

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "evals/memory-review-cases.json"


def load_mcp():
    loader = importlib.machinery.SourceFileLoader("review_eval_mcp", str(ROOT / "bin/agent-memory-mcp"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def scenario_rows():
    groups = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for group, pairs in groups.items():
        for number, (ident, old, query, *subject) in enumerate(pairs):
            # Each project has several neighboring test cases. Shared background
            # entries are used as additional distractors for every query.
            project = "fixture-" + str(number % 3)
            memory_project = "foreign-" + project if group == "different_project" else project
            scope = {
                "subject": subject[0],
                "value": "old",
                "version_axis": "suite",
                "version": "[1.0,2.0)" if group == "different_version" else "[1.0,3.0)",
            } if subject else {}
            yield group, ident, old, query, project, memory_project, scope


def legacy_query(conn, mcp, query, limit, eligible=None):
    terms = mcp.safe_fts_query(query)
    rows = conn.execute(
        """SELECT m.id FROM memory_fts f JOIN memories m ON m.id = f.memory_id
           WHERE memory_fts MATCH ? AND m.status = 'active' ORDER BY bm25(memory_fts)""",
        (terms,),
    )
    return [row["id"] for row in rows if eligible is None or row["id"] in eligible][:limit]


def evaluate():
    mcp = load_mcp()
    cases = list(scenario_rows())
    with tempfile.TemporaryDirectory(prefix="memory-review-fixture-") as directory:
        mcp.ROOT = Path(directory)
        mcp.DB_PATH = mcp.ROOT / "indexes/memory.sqlite"
        mcp.load_policy = lambda: {"agents": {"codex": {"max_sensitivity": "project-public"}}}
        wiki = mcp.ROOT / "wiki/nodes"
        wiki.mkdir(parents=True)
        def fixture(ident, title, project, scope=None):
            meta = {"id": ident, "title": title, "status": "active", "type": "knowledge_node",
                    "scope": "project" if project else "global", "project": project,
                    "sensitivity": "project-public"}
            if scope:
                meta["review_scope"] = scope
            (wiki / (ident + ".md")).write_text(mcp.markdown_with_frontmatter(meta, title), encoding="utf-8")
        for _, ident, old, _, _, project, scope in cases:
            fixture(ident, old, project, scope)
        for number, title in enumerate((
            "部署流程与发布说明", "应用配置目录", "测试结果和构建日志", "故障回滚审批",
            "日志发布规范", "数据同步网络延迟", "离线构建依赖清单", "在线缓冲空间",
            "通用缓存策略", "代码签名流程", "主分支操作说明", "二级索引查询",
        )):
            fixture("background-" + str(number), title, "")
        before = {path.name: path.read_bytes() for path in wiki.iterdir()}
        mcp.refresh_index()
        rows = []
        with closing(mcp.connect_db()) as conn:
            pools = {project: list(active_pool(conn, mcp, project, "codex"))
                     for project in sorted({case[4] for case in cases})}
            for group, ident, old, query, project, _, scope in cases:
                pool = pools[project]
                baseline = legacy_query(conn, mcp, query, 10)
                scoped = legacy_query(conn, mcp, query, 10, {item["id"] for item in pool})
                query_scope = dict(scope, value="new", version="[2.0,3.0)") if scope else {}
                source = dict(project=project, scope="project", review_scope=query_scope)
                candidates = rank_candidates(conn, mcp, pool, [query], source=source)
                text_only = rank_candidates(conn, mcp, pool, [query])
                ids = [candidate["id"] for candidate in candidates]
                selected = next((candidate for candidate in candidates if candidate["id"] == ident), None)
                rows.append({"id": ident, "group": group, "old": old, "query": query,
                             "legacy_at_3": ident in baseline[:3], "legacy_at_10": ident in baseline,
                             "scoped_fts_at_10": ident in scoped,
                             "text_only_at_10": any(candidate["id"] == ident for candidate in text_only),
                             "review_at_10": ident in ids,
                             "relation": selected["relation"] if selected else None})
        assert before == {path.name: path.read_bytes() for path in wiki.iterdir()}
    return rows


def render(rows):
    positives = ("duplicate", "conflict")
    metrics = ("legacy_at_3", "legacy_at_10", "scoped_fts_at_10", "text_only_at_10", "review_at_10")
    lines = [
        "# 复盘机制阶段 1–2 验收报告",
        "",
        "使用预先标注的 60 组合成案例，以及 12 条共享干扰记忆。脚本在独立临时库运行，不读取个人知识库。",
        "传统基线使用原相似提示的 FTS5 OR 查询与 BM25 排序。按范围过滤的 FTS 基线使用与新版相同的项目候选池。",
        "新版仅文本列关闭输入侧议题和版本字段。完整版允许使用样本预先标注的结构化议题，未把这部分增益归为纯文本召回。",
        "对同义和冲突两组，命中表示指定旧条目出现在前 K 条，尚未评价模型对含义或证据的判断。",
        "",
        "| 样本 | 数量 | 旧 FTS @3 | 旧 FTS @10 | 同范围 FTS @10 | 新版仅文本 @10 | 新版完整 @10 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for group, title in (("duplicate", "同义与重复"), ("conflict", "同议题冲突"), ("total", "两组合计")):
        subset = [row for row in rows if row["group"] == group or
                  (group == "total" and row["group"] in positives)]
        values = " | ".join(f"{sum(row[key] for row in subset)}/{len(subset)}" for key in metrics)
        lines.append(f"| {title} | {len(subset)} | {values} |")
    lines.extend(["", "## 范围和并存检查", ""])
    for group, title in (("different_version", "不同版本，标记为范围不重叠"),
                         ("different_project", "其他项目，无候选泄漏"),
                         ("complementary", "互补内容，无错误冲突提示")):
        subset = [row for row in rows if row["group"] == group]
        expected = {"different_version": "different_scope", "different_project": None, "complementary": "related"}[group]
        count = sum(row["relation"] == expected or (group == "complementary" and row["relation"] is None)
                    for row in subset)
        lines.append(f"- {title}，{count}/{len(subset)}。")
    lines.extend(["", "## 漏判案例", "", "| 样本 | 旧经验标题 | 新输入 | 旧 FTS @10 | 同范围 FTS @10 | 新版仅文本 @10 | 新版完整 @10 |",
                  "|---|---|---|---|---|---|---|"])
    for row in rows:
        if row["group"] in positives and not all(row[key] for key in metrics[1:]):
            outcomes = " | ".join("命中" if row[key] else "漏判" for key in metrics[1:])
            lines.append(f"| {row['id']} | {row['old']} | {row['query']} | {outcomes} |")
    still_missing = Counter(row["group"] for row in rows if row["group"] in positives and not row["review_at_10"])
    lines.extend(["", f"新版剩余漏判为同义 {still_missing['duplicate']} 组、冲突 {still_missing['conflict']} 组。",
                  "这些例子刻意缺少共同术语、已登记别名和结构化议题。当前检索没有可用的证据把两段话关联。",
                  "未用真实会话测量召回效果。此报告只评估候选检索和范围标记，审批执行顺序保持原样。"])
    return "\n".join(lines)


if __name__ == "__main__":
    print(render(evaluate()))
