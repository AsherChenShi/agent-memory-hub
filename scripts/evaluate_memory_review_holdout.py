#!/usr/bin/env python3
"""Run a fixed raw-text holdout against both review rankers at Recall@10."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import tempfile

from evaluate_memory_review import load_mcp
from memory_review import active_pool, rank_candidates

ROOT = Path(__file__).resolve().parents[1]
HOLDOUT = ROOT / "evals/memory-review-holdout.json"
REWRITES = ROOT / "evals/memory-review-holdout-rewrites.json"
ORIGINAL = ROOT / "evals/memory-review-cases.json"
REGRESSION_IDS = {"d19", "d20", "c19", "c20"}
LIMIT = 10


def _scenarios(fixture):
    for case_id, memory, query in fixture["positives"]:
        yield case_id, case_id.rsplit("-", 1)[0], "positive", memory, query
    for case_id, condition, memory, query in fixture["scope_controls"]:
        yield case_id, "other", condition, memory, query
    original = json.loads(ORIGINAL.read_text(encoding="utf-8"))
    for cases in original.values():
        for case_id, memory, query, *_ in cases:
            if case_id in REGRESSION_IDS:
                yield case_id, "other", "regression", memory, query


def _write_memory(mcp, wiki, item_id, title, project, sensitivity="project-public"):
    meta = {
        "id": item_id, "title": title, "status": "active",
        "type": "knowledge_node", "scope": "project" if project else "global",
        "project": project, "sensitivity": sensitivity,
    }
    (wiki / f"{item_id}.md").write_text(mcp.markdown_with_frontmatter(meta, title), encoding="utf-8")


def evaluate():
    fixture = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    scenarios = list(_scenarios(fixture))
    rewrites = json.loads(REWRITES.read_text(encoding="utf-8"))
    assert set(rewrites) == {case_id for case_id, _, condition, _, _ in scenarios if condition == "positive"}
    mcp = load_mcp()
    with tempfile.TemporaryDirectory(prefix="memory-review-holdout-") as directory:
        mcp.ROOT = Path(directory)
        mcp.DB_PATH = mcp.ROOT / "indexes/memory.sqlite"
        mcp.load_policy = lambda: {"agents": {"codex": {
            "max_sensitivity": "project-public", "sensitive_access": "reference_only",
        }}}
        wiki = mcp.ROOT / "wiki/nodes"
        wiki.mkdir(parents=True)
        for index, text in enumerate(fixture["background"]):
            _write_memory(mcp, wiki, f"shared-{index:02}", text, "")
        for case_id, topic, condition, memory, query in scenarios:
            project = "another-" + case_id if condition == "project" else case_id
            _write_memory(mcp, wiki, case_id, memory, project)
            for index, title in enumerate(fixture["hard_negatives"][topic]):
                _write_memory(mcp, wiki, f"{case_id}-near-{index:02}", title, case_id)
            _write_memory(mcp, wiki, f"{case_id}-restricted", query, case_id, "local-private")

        before = {path.name: path.read_bytes() for path in wiki.iterdir()}
        mcp.refresh_index()
        rows = []
        with closing(mcp.connect_db()) as conn:
            for case_id, topic, condition, memory, query in scenarios:
                pool = list(active_pool(conn, mcp, case_id, "codex"))
                source = {"project": case_id, "scope": "project"}
                legacy = rank_candidates(conn, mcp, pool, [query], source=source, limit=LIMIT, expand=False)
                expanded = rank_candidates(conn, mcp, pool, [query], source=source, limit=LIMIT, expand=True)
                reranked = rank_candidates(conn, mcp, pool, rewrites[case_id], source=source,
                                           limit=LIMIT) if case_id in rewrites else []
                # Match the native refinement order at a fixed evaluation cutoff.
                combined = {hit["id"]: hit for hit in reranked}
                for hit in expanded:
                    combined.setdefault(hit["id"], hit)
                rows.append({
                    "id": case_id, "topic": topic, "condition": condition,
                    "memory": memory, "query": query, "baseline": legacy, "expanded": expanded,
                    "refined": list(combined.values())[:LIMIT],
                })
        assert before == {path.name: path.read_bytes() for path in wiki.iterdir()}
    return rows


def _position(row, ranker):
    return next((rank for rank, hit in enumerate(row[ranker], 1) if hit["id"] == row["id"]), None)


def _average_others(rows, ranker):
    extra = sum(len(row[ranker]) - bool(_position(row, ranker)) for row in rows)
    return extra / len(rows)


def _checks(rows):
    expected_limits = {"baseline", "expanded", "refined"}
    controls = [
        (row, ranker, hit) for row in rows for ranker in expected_limits for hit in row[ranker]
    ]
    restricted = sum(hit["id"].endswith("-restricted") for _, _, hit in controls)
    foreign = sum(hit["id"] == row["id"] for row, _, hit in controls if row["condition"] == "project")
    raw_conflict = sum(hit["relation"] == "possible_conflict" for _, _, hit in controls)
    version_unknown = [
        hit["scope_overlap"] == "unknown"
        for row, ranker, hit in controls
        if ranker != "refined" and row["condition"] == "unknown_version" and hit["id"] == row["id"]
    ]
    counts = {
        "restricted": restricted, "foreign": foreign, "raw_conflict": raw_conflict,
        "version_unknown": sum(version_unknown), "version_found": len(version_unknown),
    }
    assert all(len(row[ranker]) <= LIMIT for row in rows for ranker in expected_limits)
    assert not any(counts[key] for key in ("restricted", "foreign", "raw_conflict"))
    assert all(version_unknown)
    return counts


def render(rows):
    positive = [row for row in rows if row["condition"] == "positive"]
    controls = _checks(rows)
    checksum = hashlib.sha256(HOLDOUT.read_bytes()).hexdigest()
    titles = {
        "resume": "中断续作", "write": "去重与单次生效", "schedule": "调度时间",
        "retention": "数据留存", "other": "其他工程经验", "all": "总体",
    }
    lines = [
        "# 复盘召回补搜验收报告",
        "",
        "每条新查询只有原始文本和项目。两版使用同一批同项目和全局候选，以及相同的前 10 条预算。",
        "基线使用 e243f2c 的词法候选排序。新版开启本地议题补搜。两版均未接收预填议题、值或版本。",
        "24 个留出正例和 6 个范围及语义近邻对照在运行新版前固定。每题放入 5 条主题近邻和 16 条共享背景。",
        f"留出样本 SHA-256 为 `{checksum}`。",
        "",
        "| 主题 | 基线命中 | 本地议题补搜命中 | 加模型改写命中 | 平均非目标候选（基线 / 本地 / 改写） |",
        "|---|---:|---:|---:|---:|",
    ]
    for topic, title in titles.items():
        subset = [row for row in positive if topic == "all" or row["topic"] == topic]
        rankers = ("baseline", "expanded", "refined")
        hits = " | ".join(f"{sum(bool(_position(row, ranker)) for row in subset)}/{len(subset)}" for ranker in rankers)
        means = " / ".join(f"{_average_others(subset, ranker):.2f}" for ranker in rankers)
        lines.append(f"| {title} | {hits} | {means} |")
    known = [row for row in rows if row["condition"] == "regression"]
    improved = sum(_position(row, "expanded") is not None and _position(row, "baseline") is None for row in positive)
    degraded = sum(_position(row, "expanded") is None and _position(row, "baseline") is not None for row in positive)
    known_hits = sum(_position(row, "expanded") is not None for row in known)
    lines.extend([
        "",
        "命中指唯一标注的旧记忆进入前 10 条。非目标条目数是这份合成测试中附带候选的数量，可用来观察审阅负担。",
        f"原漏判回归覆盖 {known_hits}/{len(known)}，独立留出样本找回 {improved} 条、丢失 {degraded} 条。",
        "留出样本来自同一轮合成设计，可以区分本次实现的召回增量。实际业务会话的覆盖和精准度仍需另测。",
        "",
        "## 原验收剩余四例与留出漏判",
        "",
        "模型改写由只收到新查询的 Codex Agent 一次生成，保存在 `evals/memory-review-holdout-rewrites.json`，未提供旧标题或匹配标签。每个留出正例都补搜一次，用相同的候选排序顺序复现结果。定时任务仅在候选覆盖不足时补搜。",
        "",
        "| 样本 | 旧记忆 | 查询 | 基线名次 | 本地议题名次 | 模型改写名次 |",
        "|---|---|---|---:|---:|---:|",
    ])
    for row in rows:
        before, after = _position(row, "baseline"), _position(row, "expanded")
        if row["condition"] == "regression" or (row["condition"] == "positive" and (before is None or after is None)):
            refined = (_position(row, "refined") or "漏判") if row["condition"] == "positive" else "未测"
            lines.append(f'| {row["id"]} | {row["memory"]} | {row["query"]} | {before or "漏判"} | {after or "漏判"} | {refined} |')
    lines.extend([
        "",
        "## 权限与范围对照",
        "",
        f"- 其他项目和受限正文误返回数分别为 {controls['foreign']} 和 {controls['restricted']}。",
        f"- 两版检索到 {controls['version_found']} 个纯文本版本对照结果，其中 {controls['version_unknown']} 个保留范围未核对。",
        f"- 所有原文输入共产生 {controls['raw_conflict']} 条需要结构化证据才能提出的冲突标签。",
        "",
        "本报告使用临时 Markdown 和 SQLite，不读取或改动实际资料库。模型改写结果只代表这次合成样本测量，实际定时运行的召回、冲突判断质量和人工审阅负担需另测。",
        "",
        "复跑命令为 `python3 -B scripts/evaluate_memory_review_holdout.py`。",
    ])
    return "\n".join(lines)


if __name__ == "__main__":
    print(render(evaluate()))
