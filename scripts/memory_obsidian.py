"""Build local Obsidian governance views from the vault's Markdown and policies."""

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timezone
from heapq import nlargest
import html
from itertools import combinations
import json
import logging
from pathlib import Path, PurePosixPath
import posixpath
import re
import sqlite3
import subprocess
import time
from urllib.parse import unquote

import memory_delegation
import memory_feedback
import memory_overlay
import memory_projects
import memory_episodes
import memory_semantics
import memory_embeddings
from memory_captures import backfill_titles, bare_title, capture_title, readable_title, redact_urls_in_text
from memory_coauthor import review_item
from memory_conflicts import HISTORICAL_STATUSES, active_canonical, conflict_groups, governing_rule, topic_conflicts
from memory_episodes import private_write, vault_lock
from memory_metrics import analyze
from memory_provenance import EVENT_REF, RootProvenance, normalize_ref
from memory_review import local_review_pool, proposal_pool, rank_similar
from memory_tiers import governance_pool, proposal_risk, proposal_tier
from memory_review_card import proposal_sections, replacement_refs
from memory_trace import pack_records, references


VIEWS = (
    "Dashboard.md", "Review-Inbox.base", "Active-Memories.base", "Governance-Alerts.base",
    "Lineage-Graph.md", "Lineage.canvas",
)
BANNER = (
    "> Derived, gitignored governance view. "
    "Rebuild with `bin/agent-memory-cli obsidian sync`."
)
COLORS = (
    ('path:"obsidian"', 0xA78BFA),
    ('[status:superseded] OR [status:recalled] OR [status:expired] OR [status:rejected] OR path:"inbox/rejected"', 0x64748B),
    ('[status:proposed] OR path:"inbox" OR path:"sources"', 0xF59E0B),
    ('[sensitivity:local-private] OR [sensitivity:confidential] OR [sensitivity:secret]', 0xFB7185),
    ('path:"projects" OR path:"wiki/decisions"', 0x34D399),
    ('path:"wiki" OR path:"profile" OR path:"agents"', 0x38BDF8),
)
PLUGIN_ID = "agent-memory-hub"
PLUGIN_VERSION = "3.7.0"
PLUGIN_FILES = ("main.js", "styles.css", "manifest.json")
PLUGIN_DIR = Path("plugins") / PLUGIN_ID
COMMUNITY_PLUGINS = "community-plugins.json"
CONFIG_PROBES = (
    ".obsidian/graph.json", ".obsidian/bookmarks.json", ".trash/removed.md",
    f".obsidian/{COMMUNITY_PLUGINS}", *(f".obsidian/{PLUGIN_DIR}/{name}" for name in PLUGIN_FILES),
)
NOTE_FIELDS = ("id", "path", "title", "type", "project", "sensitivity")
AGENT_FIELDS = ("role", "max_sensitivity", "sensitive_access", "write_mode", "cloud_processing")
CONFLICT_FIELDS = (*NOTE_FIELDS, "scope", "authority_level", "updated_at", "summary")
BODY_PREVIEW_LENGTH = 480
STALE_GROUPS = {
    "protected": "Rank-Protected Rules & Preferences",
    "decay": "Decay-Demoted Factual / Inferred Notes",
    "other": "Other Stale Notes",
}


@dataclass
class Note:
    path: Path
    meta: dict
    body: str

    @property
    def review_text(self):
        return self.body if self.path.parts[0] == "inbox" else ""

    @property
    def id(self):
        return str(self.meta.get("id") or self.path.stem)

    @property
    def title(self):
        return str(self.meta.get("title") or next((line[2:].strip() for line in self.body.splitlines()
                                                  if line.startswith("# ") and line[2:].strip()), self.id))


def vault_notes(root, mcp):
    notes = []
    for path in sorted(mcp.iter_indexable_files()):
        if path.suffix.lower() != ".md":
            continue
        relative = path.relative_to(root)
        meta, body = mcp.split_frontmatter(path.read_text(encoding="utf-8"))
        role = lineage_role(relative)
        if meta or role:
            notes.append(Note(relative, meta, body if role or relative.parts[0] == "inbox" else ""))
    return notes


def pending_notes(notes, folder):
    parent = Path("inbox") / folder
    return [note for note in notes if note.path.parent == parent and note.meta.get("status") == "proposed"]


def active_notes(notes):
    return [note for note in notes if note.meta.get("status") == "active"
            and note.path.parts[0] in {"wiki", "profile", "agents", "projects"}]


def plain(value):
    if value is None or value == "":
        return "—"
    value = html.escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([|\[\]`*_~])", r"\\\1", value)


def roster_roles(root, mcp):
    registry = root / "agents/registry.md"
    if not registry.is_file():
        return {}
    roles = {}
    for line in registry.read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and len(cells := line.strip("|").split("|")) == 4:
            agent, _, role, _ = (cell.strip() for cell in cells)
            roles[mcp.canonical_agent_id(agent.lower().replace(" ", "_"))] = role
    return roles


def agents_data(root, mcp):
    roles = roster_roles(root, mcp)
    agents = []
    for agent in sorted(mcp.load_policy().get("agents", {})):
        policy = mcp.agent_policy(agent, allow_fallback=False)
        agents.append({"id": agent, **{field: policy.get(field) for field in AGENT_FIELDS},
                       "role": policy.get("role") or roles.get(agent)})
    return agents


def exposure_matrix(root, mcp):
    lines = [
        "## Agent 可见性与信任矩阵", "",
        "| Agent | 角色 | 最高敏感级别 | 敏感内容访问 | 写入模式 | 云端处理 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for agent in agents_data(root, mcp):
        lines.append("| " + " | ".join(plain(agent[field]) for field in ("id", *AGENT_FIELDS)) + " |")
    return lines


def similar_memories(conn, mcp, note, active_paths, pools):
    meta = note.meta
    project = str(meta.get("project") or "")
    agent = str(meta.get("proposed_by") or meta.get("captured_by") or "codex")
    key = (project, agent)
    if key not in pools:
        pools[key] = [item for item in proposal_pool(conn, mcp, project, agent) if item["path"] in active_paths]
    candidates = rank_similar(pools[key], {**meta, "id": note.id, "title": note.title, "body": note.review_text})
    return [{field: item[field] for field in ("id", "path", "type", "title")} for item in candidates]


def stale_warning(mcp, meta):
    return mcp.compute_stale_warning(
        meta.get("type") or "source",
        meta.get("authority_level") or meta.get("authority") or "trusted_source",
        meta.get("last_validated_at"), meta.get("observed_at") or meta.get("created_at") or meta.get("updated_at"),
        scope=meta.get("scope") or "global", project=meta.get("project"), tags=meta.get("tags"),
    )


def stale_group(meta):
    if meta.get("type") == "preference" or governing_rule(meta):
        return "protected"
    if meta.get("type") in {"knowledge_node", "pitfall", "procedural", "decision"}:
        return "decay"
    return "other"


def stale_notes(active, hygiene):
    groups = {key: [] for key in STALE_GROUPS}
    for note in active:
        warning = hygiene[note.path.as_posix()]["stale_warning"]
        if warning:
            groups[stale_group(note.meta)].append((note, warning))
    for group in groups.values():
        group.sort(key=lambda entry: (-entry[1]["days_since"], entry[0].path))
    return groups


def active_hygiene(conn, mcp, notes, repo_root):
    counts = {row["memory_id"]: row for row in conn.execute(
        "SELECT * FROM memory_feedback_buckets"
    )}
    indexed = {row["path"]: row for row in conn.execute(
        "SELECT path, type, authority_level, status, updated_at, last_validated_at, evidence_meta FROM memories"
    )}
    today = date.today()
    result = {}
    for note in notes:
        path = note.path.as_posix()
        memory_id = str(note.meta.get("id") or path)
        anchors = mcp.probe_anchors(mcp.anchor_metadata(note.meta), repo_root)
        buckets = memory_feedback.buckets(counts.get(memory_id, {}))
        feedback = mcp.feedback_metadata(buckets["human_helpful"] + buckets["agent_helpful"],
                                         buckets["human_misleading"] + buckets["agent_misleading"],
                                         buckets=buckets)
        stale = stale_warning(mcp, note.meta)
        group = stale_group(note.meta)
        row = indexed.get(path)
        freshness_state = "review"
        freshness = "可打开笔记核对其有效性。"
        if stale and group == "protected":
            freshness_state = "protected"
            freshness = "系统保留了规则或偏好的搜索排序。"
        elif stale and row is not None:
            rank_item = dict(row, stale_warning=stale, access="allow")
            if mcp.stale_rank_penalty(dict(row, **buckets), rank_item, json.loads(row["evidence_meta"]), today):
                freshness_state = "demoted"
                freshness = "全文关键词搜索时，系统会温和降低这条逾期记忆的排序权重。"
            elif memory_feedback.protects_from_decay(buckets):
                freshness_state = "validated"
                freshness = "系统根据已有的有用反馈保留了搜索排序。"
        result[path] = {
            "anchor_missing": anchors.get("anchor_missing", []),
            "invalid_anchors": anchors.get("invalid_anchors", []),
            **feedback,
            "feedback_warning": feedback.get("feedback_warning"),
            "stale_warning": stale,
            "freshness_story": freshness,
            "freshness_state": freshness_state,
            "flagged": bool(anchors or feedback.get("feedback_warning") or stale),
        }
    return result


SUPPRESSED_STATUS = "已自动移出默认上下文注入（保留按需搜索）"
FRESHNESS_POLICY = ("规则与偏好的搜索排序不受时间衰减影响，规则变更时核对即可。"
                    "事实与推断逾期且缺少近期验证或有效反馈时，系统会在关键词搜索中温和降权。")


def governance_diagnostics(root, mcp, conn, proposals, captures, conflicts, hygiene, *, include_rates=False):
    pending = max(proposals, key=lambda item: item["tier"], default=None)
    inbox = "提案与采集收件箱有待分拣" if proposals and captures else (
        "提案等待审批" if proposals else "采集收件箱等待分拣" if captures else "收件箱清爽无积压")
    review = (f"优先核对 {pending['tier']} 提案《{pending['title']}》。" if pending else
              f"从采集条目《{captures[0]['title']}》开始核对来源。" if captures else "当前没有待审提案或采集。")
    conflict = f"有 {len(conflicts)} 组需要人工裁决。" if conflicts else "当前没有需要人工裁决的记忆。"
    stale = any(item["stale_warning"] for item in hygiene.values())
    freshness = "有超期记忆待核对。" if stale else "巡检范围内没有超期记忆。"
    if any(item["anchor_missing"] or item["invalid_anchors"] for item in hygiene.values()):
        freshness += "有来源锚点需要重新核实。"
    overview = {
        "review": {"headline": inbox, "detail": review},
        "conflicts": {"headline": "有记忆待裁决" if conflicts else "当前无待裁决记忆", "detail": conflict},
        "context": {"headline": "记忆需要复核" if stale else "记忆保鲜巡检正常", "detail": freshness},
    }
    try:
        metrics = analyze(root, mcp, conn=conn)
    except (OSError, ValueError) as error:
        overview["context"]["detail"] += "召回与启动诊断暂不可用。"
        return {"overview": overview, "summary": freshness, "error": str(error),
                "freshness_policy": FRESHNESS_POLICY}

    suppressed = metrics["auto_suppressed_from_pack"]
    for item in suppressed:
        explanations = []
        for reason, agents in item["reasons"].items():
            if reason == "blind_reference":
                clients = "、".join(agents)
                explanations.append(f"{clients} 反复收到脱敏占位符，尚无授权深读或有用反馈。")
            else:
                explanations.append("该条目反复被召回，尚无深读或有用反馈。")
        item.update(explanation="".join(explanations), status_text=SUPPRESSED_STATUS)
    overview["context"]["detail"] += (
        f"默认包已暂停注入《{suppressed[0]['title']}》" + ("等低效条目。" if len(suppressed) > 1 else "。")
        if suppressed else "当前没有需要暂停注入的低效条目。"
    )

    helpful, misleading = metrics["helpful"], metrics["misleading"]
    recalled = ("默认上下文召回已有运行记录。" if metrics["context_pack_events"] else
                "已记录按需召回，仍待观察默认上下文的运行情况。" if metrics["recall_events"] else
                "尚无召回记录，首次运行后可在这里查看。")
    if misleading:
        trust = f"已收到 {misleading} 次误导反馈。结合下方证据核对原笔记，确认是否需要修订或撤回。"
    elif helpful:
        trust = f"已收到 {helpful} 次有用反馈，暂未记录误导。继续用实测证据核对关键记忆。"
    else:
        trust = "尚无反馈可用来判断召回实效。自动反馈会随实测验证和符合条件的记忆变更记录证据。"
    lifecycle = ("近 30 天有记忆被替代、撤回或驳回，可在演化时间线追溯原因。" if metrics["churn_count_30d"]
                 else "近 30 天没有记录到替代、撤回或驳回。")

    startup = metrics["startup_sizes"]
    warnings = []
    for file in startup["truncation_warnings"]:
        path = Path(file["path"])
        name = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
        condition = "超过高水位，宿主可能截断" if file["level"] == "high" else "接近宿主读取上限"
        warnings.append({"path": name, "level": file["level"],
                         "detail": f"{name} {condition}。可将细节移到链接笔记，给启动规则留出空间。"})
    startup_summary = ("部分启动文件需要检查读取空间。" if warnings else
                       "已检查的客户端启动规则均低于大小告警水位。" if startup["files"] else
                       "尚未找到可检查的客户端启动规则。")

    evidence = metrics["recent_auto_feedback"]
    for item in evidence:
        actor = item.get("agent") or "系统"
        title = item.get("title") or item["id"]
        verified = item.get("signal_source") in {"agent_verified", "episode_verified"}
        verb = "验证了" if verified else "记录了"
        verdict = "有效" if item["verdict"] == "helpful" else "存在误导或已过时"
        item["story"] = f"{actor} {verb}《{title}》{verdict}。实测或流转依据：{item['evidence']}"

    return {
        "overview": overview,
        "summary": recalled + trust + overview["context"]["detail"] + lifecycle,
        "trust": trust,
        "recall_state": "pack" if metrics["context_pack_events"] else "on_demand" if metrics["recall_events"] else "unobserved",
        "feedback_state": "misleading" if misleading else "helpful" if helpful else "unobserved",
        "feedback_counts": {"helpful": helpful, "misleading": misleading,
                            "verified": metrics["agent_verified_helpful"] + metrics["agent_verified_misleading"]},
        "followup_reads_observed": bool(metrics["followup_gets"]),
        "recent_lifecycle_changes": bool(metrics["churn_count_30d"]),
        **({key: metrics[key] for key in ("misleading_recall_rate", "churn_rate_30d", "churn_count_30d")}
           if include_rates else {}),
        "freshness_policy": FRESHNESS_POLICY,
        "auto_suppressed_from_pack": suppressed,
        "evidence_stories": evidence,
        "top_misleading": metrics["top_misleading"],
        "startup_summary": startup_summary,
        "startup_state": "warning" if warnings else "ok" if startup["files"] else "unobserved",
        "startup_warnings": warnings,
    }


def health_summary(root, mcp, conn, proposals, captures, hygiene):
    pool = list(governance_pool(conn))
    diagnostics = governance_diagnostics(
        root, mcp, conn,
        [{"title": note.title, "tier": proposal_tier(conn, mcp, note.meta, note.review_text, pool)} for note in proposals],
        [{"title": note.title} for note in captures], conflicts_data(conn), hygiene,
    )
    overview = diagnostics["overview"]
    lines = ["## 总体运行诊断", "", "> [!info] 治理简报", f"> {plain(diagnostics['summary'])}", "",
             f"- **{overview['review']['headline']}**。{plain(overview['review']['detail'])} [[obsidian/Review-Inbox.base|进入分拣]]",
             f"- **{overview['conflicts']['headline']}**。{plain(overview['conflicts']['detail'])} [[obsidian/Lineage-Graph|查看血缘]]",
             "", "### 上下文自动降噪与常驻治理", ""]
    if diagnostics.get("error"):
        lines.extend([f"> [!warning] {plain(diagnostics['error'])}", "", FRESHNESS_POLICY])
        return lines
    for item in diagnostics["auto_suppressed_from_pack"]:
        name = mcp.obsidian_wikilink(item["path"], item["title"])
        lines.append(f"- {name}。{plain(item['explanation'])} **{item['status_text']}**。"
                     "如仍需常驻，可在健康与维护中恢复默认注入。")
    if not diagnostics["auto_suppressed_from_pack"]:
        lines.append("当前没有达到自动降噪条件的条目。")
    lines.extend(["", "### 召回实效与验证证据流", "", diagnostics["trust"], ""])
    for entry in diagnostics["evidence_stories"]:
        lines.append(f"- {plain(entry['story'])}")
        if entry.get("path"):
            lines.append(f"  - {mcp.obsidian_wikilink(entry['path'], '打开证据对应笔记')}")
    if not diagnostics["evidence_stories"]:
        lines.append("尚无带证据的自动反馈。")
    lines.extend(["", "可在健康与维护中预览会话归因并提交人工覆盖。", "",
                  "### 知识保鲜与启动安全", "", FRESHNESS_POLICY, "", diagnostics["startup_summary"]])
    lines.extend(f"- {plain(item['detail'])}" for item in diagnostics["startup_warnings"])
    return lines


def dashboard(root, mcp, conn, active, proposals, captures, hygiene, stale):
    lines = [
        "# Agent Memory Hub 治理总览", "",
        "> 此治理视图由工具生成，已通过 Git 忽略规则排除。运行 `bin/agent-memory-cli obsidian sync` 可刷新。", "",
        "- [[obsidian/Active-Memories.base|正式记忆表]]",
        "- [[obsidian/Review-Inbox.base|待审收件箱]]",
        "- [[obsidian/Governance-Alerts.base|治理预警]]",
        "- [[obsidian/Lineage.canvas|记忆血缘画布]]",
        "- [[obsidian/Lineage-Graph|记忆血缘与关系图谱]]", "",
        *health_summary(root, mcp, conn, proposals, captures, hygiene), "",
        "## 日常维护", "",
        "从命令面板打开 **Agent Memory Hub → 健康与维护**，预览续期候选、检查超期笔记和待审队列。", "",
        "- 运行 `bin/agent-memory-cli evolve renew` 预览续期候选，核对后再应用。",
        "- 运行 `bin/agent-memory-cli proposals list` 查看待审提案。",
        "- 打开记忆后，可从命令面板或笔记透视标记 👍 有用或 👎 误导。"
        "命令为 `bin/agent-memory-cli hygiene feedback MEMORY_ID --helpful`（或 `--misleading`）。",
        '- 撤回超期记忆时填写原因。命令为 `bin/agent-memory-cli memory recall MEMORY_ID --reason "说明原因"`。', "",
        *exposure_matrix(root, mcp),
        "", "## 待审收件箱（B 区）",
    ]
    emergency = mcp.emergency_state()
    if emergency["mode"] != "normal":
        lines[2:2] = [
            f"> [!{'danger' if emergency['mode'] == 'shutdown' else 'warning'}] 紧急模式 · {emergency['mode']}",
            f"> {plain(emergency['reason'])}", "",
        ]
    active_paths = {note.path.as_posix() for note in active}
    pools = {}
    tier_pool = list(governance_pool(conn))
    for title, queue in (("提案", proposals), ("待审采集条目", captures)):
        lines.extend(["", f"### {title}", ""])
        if not queue:
            lines.append("暂无待审项。")
        for note in queue:
            meta = note.meta
            candidates = similar_memories(conn, mcp, note, active_paths, pools)
            similar = ", ".join(mcp.obsidian_wikilink(item["path"], item["id"]) for item in candidates)
            link = mcp.obsidian_wikilink(note.path.as_posix(), note.title)
            details = " · ".join(f"{label} {plain(meta.get(name))}" for name, label in
                                 (("type", "类型"), ("project", "项目"), ("sensitivity", "敏感级别")))
            proposal = note.path.parent.name == "proposals"
            tier = f"[{proposal_tier(conn, mcp, meta, note.review_text, tier_pool)}] " if proposal else ""
            lines.extend([f"- {tier}{link} — {details}", f"  - 相似正式记忆 · {similar or '未找到'}"])
            if proposal and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", note.path.stem):
                ident = note.path.stem
                lines.append(f"  - 批准 · `bin/agent-memory-cli proposals approve {ident}`")
                lines.append(f'  - 驳回 · `bin/agent-memory-cli proposals reject {ident} --reason "..."`')
    lines.extend(["", "## 超期记忆预警", ""])
    if not any(stale.values()):
        lines.append("暂无正式记忆达到超期阈值。")
    sections = {
        "protected": ("排序保护的规则与偏好", "系统保留这些笔记的搜索排序。规则变更时可核对原笔记。"),
        "decay": ("超期的事实与推断记忆", "优先复核仍在使用的事实。可预览安全续期、替换过时内容或撤回归档。"),
        "other": ("其他超期笔记", "请核对笔记当前是否仍有效。"),
    }
    for key, group in stale.items():
        if key == "other" and not group:
            continue
        title, guide = sections[key]
        lines.extend(["", f"### {title}", "", guide, ""])
        for note, warning in group:
            lines.append(f"- {mcp.obsidian_wikilink(note.path.as_posix(), note.id)} — "
                         f"距上次参考日期已过 {warning['days_since']} 天，超过 {warning['threshold_days']} 天的复核周期。"
                         f"{hygiene[note.path.as_posix()]['freshness_story']}")
    lines.extend(["", "## 锚点与反馈预警", ""])
    alerts = []
    for note in active:
        issues = hygiene[note.path.as_posix()]
        details = []
        if issues["anchor_missing"]:
            details.append("缺失锚点 · " + ", ".join(map(plain, issues["anchor_missing"])))
        if issues["invalid_anchors"]:
            details.append("无效锚点 · " + ", ".join(map(plain, issues["invalid_anchors"])))
        if issues["feedback_warning"]:
            feedback = issues["feedback"]
            details.append(f"反馈降权（有用 {feedback['helpful']} 次，误导 {feedback['misleading']} 次）")
        if details:
            alerts.append(f"- {mcp.obsidian_wikilink(note.path.as_posix(), note.id)} — " + " · ".join(details))
    lines.extend(alerts or ["暂无正式记忆触发锚点或反馈预警。"])
    return "\n".join(lines) + "\n"


def lineage_graph(mcp, active, lineage):
    lines = ["# Memory Lineage & Graph Hub", "", BANNER, "", "## Active memories by project"]
    groups = defaultdict(list)
    for note in active:
        groups[str(note.meta.get("project") or "")].append(note)
    for project, members in sorted(groups.items()):
        label = mcp.obsidian_project_link(project) or plain(project or "Global")
        lines.extend(["", f"### {label}", ""])
        lines.extend(f"- {mcp.obsidian_wikilink(note.path.as_posix(), note.id)}" for note in members)
    if not groups:
        lines.extend(["", "No active memories."])

    def mention(key):
        node = lineage["nodes"][key]
        return mcp.obsidian_wikilink(node["path"], node["title"]) if node["path"] else plain(node["title"])

    lines.extend(["", "## 血缘关系", ""])
    for edge in lineage["edges"]:
        lines.append(f"- {mention(edge['from'])} — {edge['label']} → {mention(edge['to'])}")
    if not lineage["edges"]:
        lines.append("暂无血缘关系。")
    return "\n".join(lines) + "\n"


def endpoints(prefix, note):
    return {f"{prefix}_id": note.id, f"{prefix}_path": note.path.as_posix(), f"{prefix}_title": note.title}


LINEAGE_ROLES = {
    "needs-review": "capture", "proposals": "proposal", "rejected": "proposal",
}
CANONICAL_DIRS = {"wiki", "profile", "agents", "projects"}
LINEAGE_RELATIONS = {
    "slice": ("拆解切片", "Extracted into", "3"),
    "refine": ("提炼提案", "Refined into", "4"),
    "archive": ("审批归档", "Approved into", "6"),
    "supersede": ("覆盖演化", "Replaced by", "5"),
    "derive": ("派生", "Derived into", "4"),
    "evidence": ("提供依据", "Evidence for", "3"),
    "cite": ("交叉引用", "References", "2"),
    "target": ("指向目标页", "Targets", "2"),
}
WIKILINK = re.compile(r"(?<!\\)\[\[([^\]\n]+)\]\]")
MD_LINK = re.compile(r'(?<!!)\[[^\]\n]+\]\(<?([^\s)>]+)>?(?:\s+"[^"]*")?\)')
CODE = re.compile(r"(?ms)^\s*(`{3,}|~{3,})[^\n]*\n.*?^\s*\1[ \t]*$|(?s:`+[^`]*`+)")


def lineage_role(path):
    parts = path.parts
    if len(parts) < 2:
        return None
    if parts[0] in CANONICAL_DIRS:
        return "memory"
    if parts[0] == "sources":
        return "source"
    return LINEAGE_ROLES.get(parts[1]) if parts[0] == "inbox" else None


def lineage_excerpt(note):
    declared = note.meta.get("summary")
    body = declared if isinstance(declared, str) and declared.strip() else note.body
    body = CODE.sub("", body)
    lines = []
    for line in body.splitlines():
        line = re.sub(r"^(?:[-*+]\s+|\d+\.\s+|>\s*)", "", line.strip())
        if not line or line.startswith(("#", "<!--", "http://", "https://", "|")):
            continue
        line = WIKILINK.sub(lambda match: match[1].split("|")[-1].split("#", 1)[0], line)
        line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line)
        lines.append(line.replace("**", "").replace("__", ""))
        if len(" ".join(lines)) >= 220:
            break
    excerpt = " ".join(" ".join(lines).split())
    return excerpt[:219] + "…" if len(excerpt) > 220 else excerpt


def approved_history(root, mcp, known):
    directory = root / "inbox/transactions"
    if directory.resolve() != directory:
        return
    for journal in sorted(directory.glob("*.json")):
        if journal.is_symlink() or not journal.is_file():
            continue
        try:
            record = json.loads(journal.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (not isinstance(record, dict) or record.get("state") != "committed"
                or record.get("operation") not in {"create", "merge", "supersede", "retract"}):
            continue
        files = record.get("files")
        if not isinstance(files, dict):
            continue
        for path, change in files.items():
            proposal_path = Path(path)
            if (proposal_path.parent != Path("inbox/proposals") or proposal_path.suffix != ".md"
                    or path in known or not isinstance(change, dict) or change.get("after") is not None
                    or not isinstance(change.get("before"), str)):
                continue
            meta, body = mcp.split_frontmatter(change["before"])
            ident = meta.get("id")
            if not ident or ident != journal.stem or meta.get("status") != "proposed":
                continue
            resolution = record.get("resolution")
            successor = resolution.get("successor") if isinstance(resolution, dict) else None
            if successor and meta.get("conflict_resolution") is True:
                try:
                    retained = json.loads(meta.get("retained_memory") or "null")
                except (TypeError, ValueError):
                    retained = None
                if isinstance(retained, dict) and isinstance(retained.get("path"), str):
                    target = known.get(retained["path"])
                    if target and lineage_role(target.path) == "memory" and target.id == retained.get("id") == successor:
                        yield Note(proposal_path, meta, body), retained["path"]
                        continue
            destinations = []
            for target, write in files.items():
                note = known.get(target)
                if (note is None or lineage_role(note.path) != "memory" or not isinstance(write, dict)
                        or not isinstance(write.get("after"), str)):
                    continue
                written, _ = mcp.split_frontmatter(write["after"])
                if note.id == written.get("id") and (note.id == successor or
                                                     (note.id == ident and write.get("before") is None)):
                    destinations.append(target)
            if len(destinations) == 1:
                yield Note(proposal_path, meta, body), destinations[0]


def lineage_data(mcp, notes):
    known = {note.path.as_posix(): note for note in notes
             if lineage_role(note.path) and note.meta.get("sensitivity") != "secret"}
    history = [(note, target) for note, target in approved_history(mcp.ROOT, mcp, known)
               if note.meta.get("sensitivity") != "secret"]
    archives = {note.path.as_posix(): target for note, target in history}
    known.update((note.path.as_posix(), note) for note, _ in history)
    archived_targets = set(archives.values())
    aliases = defaultdict(set)
    source_aliases = defaultdict(set)
    for key, note in known.items():
        for alias in {note.id, note.title, note.path.stem, key.removesuffix(".md")}:
            aliases[alias].add(key)
        if lineage_role(note.path) == "source":
            for field in ("source_url", "content_hash", "content_sha256"):
                for ref in references(note.meta.get(field)):
                    source_aliases[normalize_ref(ref)].add(key)
    index = mcp.read_source_index()
    for ident, record in index["sources"].items():
        indexed_path = record.get("path") if isinstance(record, dict) else None
        if isinstance(indexed_path, str) and indexed_path in known:
            aliases[ident].add(indexed_path)

    def resolve(ref, origin, roles=(), *, linked=False):
        ref = ref.strip()
        namespace, separator, target_ref = ref.partition(":")
        if separator and namespace in {"memory", "proposal"}:
            if roles and namespace not in roles:
                return None
            roles = {namespace}
            ref = target_ref
        if ref.startswith("[[") and ref.endswith("]]"):
            ref = ref[2:-2]
        if not linked and (not roles or "source" in roles):
            sources = source_aliases.get(normalize_ref(ref), ())
            if len(sources) == 1:
                return next(iter(sources))
        ref = unquote(ref.split("|", 1)[0].split("#", 1)[0].strip())
        if not ref or ref.startswith("/") or ":" in ref or "\\" in ref:
            return None
        targets = [ref]
        if linked or ref.startswith(("./", "../")):
            targets.insert(0, posixpath.normpath(str(PurePosixPath(origin).parent / ref)))
        for target in targets:
            for path in (target, target + ".md"):
                if path in known and (not roles or lineage_role(known[path].path) in roles):
                    return path
        matches = [path for path in aliases.get(ref, ()) if not roles or lineage_role(known[path].path) in roles]
        if linked and len(matches) > 1:
            # Historical snapshots have no file for Obsidian to resolve by name.
            matches = [path for path in matches if path not in archives]
        return matches[0] if len(matches) == 1 else None

    edges = set()
    primary_sources = {}

    def connect(origin, target, kind):
        if origin and target and origin != target:
            edges.add((origin, target, kind))

    for proposal, target in archives.items():
        connect(proposal, target, "archive")
    for key, note in known.items():
        meta = note.meta
        role = lineage_role(note.path)
        indexed = index["nodes"].get(note.id, {})
        indexed_source = indexed.get("source_id") if isinstance(indexed, dict) else None
        for ref in [*references(meta.get("source_path")), *references(meta.get("source_id")), *references(indexed_source)]:
            if source := resolve(ref, key, {"source"}):
                connect(source, key, "slice" if role == "capture" else "evidence")
                primary_sources.setdefault(key, source)
        for ref in references(meta.get("source_url")):
            connect(resolve(ref, key, {"source"}), key, "slice" if role == "capture" else "evidence")
        for ref in references(meta.get("supersedes")):
            connect(resolve(ref, key, {"memory"}), key, "supersede")
        for ref in references(meta.get("superseded_by")):
            connect(key, resolve(ref, key, {"memory"}), "supersede")
        for ref in references(meta.get("captured_from")):
            capture = resolve(ref, key, {"capture"})
            if role == "proposal":
                connect(capture, key, "refine")
            elif key not in archived_targets:
                connect(capture, key, "derive")
        if role == "capture":
            for ref in references(meta.get("promoted_proposal_id")):
                proposal = resolve(ref, key, {"proposal"})
                if proposal:
                    connect(key, proposal, "refine")
                elif memory := resolve(ref, key, {"memory"}):
                    connect(key, memory, "derive")
        if role == "memory":
            for ref in references(meta.get("proposal_id")):
                connect(resolve(ref, key, {"proposal"}), key, "archive")
        for ref in references(meta.get("target_page")):
            # A pending proposal can name an existing page without changing it.
            target = resolve(ref, key, {"memory"})
            if target != archives.get(key):
                connect(key, target, "target")
        for field, kind in (("derived_from", "derive"), ("evidence_refs", "evidence")):
            for ref in references(meta.get(field)):
                origin = resolve(ref, key)
                if origin and (origin, key, "supersede") not in edges and (origin, key, "slice") not in edges:
                    connect(origin, key, kind)

    edges = {(origin, target, kind) for origin, target, kind in edges
             if kind != "derive" or (origin, target, "supersede") not in edges}
    semantic_pairs = {frozenset((origin, target)) for origin, target, _ in edges}
    for key, note in known.items():
        body = CODE.sub("", note.body)
        for ref in (*WIKILINK.findall(body), *MD_LINK.findall(body)):
            target = resolve(ref, key, linked=True)
            if target and frozenset((key, target)) not in semantic_pairs:
                connect(key, target, "cite")

    nodes = {}
    for key, note in known.items():
        role = lineage_role(note.path)
        nodes[key] = {"id": note.id, "title": note.title, "summary": lineage_excerpt(note), "layer": role,
                      "type": note.meta.get("type") or role, "status": "approved" if key in archives else note.meta.get("status"),
                      "path": None if key in archives else key, "archive_path": archives.get(key)}
    supersessions = [
        {**endpoints("new", known[target]), **endpoints("old", known[origin]), "status": known[origin].meta.get("status")}
        for origin, target, kind in sorted(edges) if kind == "supersede"
    ]
    evidence = [
        {**endpoints("node", known[key]), **endpoints("source", known[source])}
        for key, source in sorted(primary_sources.items()) if key not in archives
    ]
    return {"nodes": nodes, "edges": [
        {"from": origin, "to": target, "kind": kind, "label": LINEAGE_RELATIONS[kind][0], "label_en": LINEAGE_RELATIONS[kind][1]}
        for origin, target, kind in sorted(edges)
    ], "supersessions": supersessions, "evidence": evidence}


GRAPH_COLORS = dict(zip(
    ("hub", "history", "inbox", "restricted", "project", "core"),
    (f"#{color:06X}" for _, color in COLORS),
))
GRAPH_COLORS["entity"] = "#65847e"
GRAPH_FOLDERS = CANONICAL_DIRS | {"sources", "captures"}
CAPTURE_RECORD = re.compile(r"cap_[A-Za-z0-9_.-]{1,124}\.json")
INTERNAL_REF = re.compile(
    r'(?<![\w/.:])(?:wiki|projects|profile|agents|sources|captures|inbox)/[^\s<>()\[\]"`]+?\.md\b'
)


def graph_note_path(root, relative):
    """Resolve a Web-visible Markdown path, with the same rules for graph and Inspector."""
    if not isinstance(relative, str) or any(char in relative for char in ("\\", ":", "\x00")):
        raise ValueError("invalid note path")
    parts = relative.split("/")
    if len(parts) < 2 or any(not part or part.startswith(".") for part in parts):
        raise ValueError("invalid note path")
    if (parts[0] not in GRAPH_FOLDERS
            and (parts[0] != "inbox" or parts[1] not in LINEAGE_ROLES or len(parts) != 3)):
        raise ValueError("note path is outside the console's Markdown directories")
    path = root / relative
    capture_record = parts[0] == "captures" and CAPTURE_RECORD.fullmatch(path.name)
    if (not capture_record and path.suffix.lower() != ".md") or path.resolve() != path:
        raise ValueError("unsupported note file or symbolic link")
    return path


def read_graph_note(root, mcp, relative):
    path = graph_note_path(root, relative)
    if not path.is_file():
        raise FileNotFoundError(relative)
    if path.suffix.lower() == ".md":
        return path.read_bytes()
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError("invalid capture record")
    payload = record.get("payload")
    content = payload.get("text") if isinstance(payload, dict) else ""

    def safe_text(value):
        value = redact_urls_in_text(value if isinstance(value, str) else "")
        if any(hit["rule"] != "high_entropy" for hit in mcp.secret_scan_text(value)):
            return "[Sensitive capture text omitted]"
        return value

    fields = {key: record[key] for key in ("project", "status", "source_path", "source_id", "sensitivity")
              if isinstance(record.get(key), str)}
    title = capture_title(record, body=content, fallback="")
    if title and safe_text(title) == title:
        fields["title"] = title
    fields.update(id=path.stem, type="capture")
    fields.setdefault("sensitivity", "local-private")
    fields.setdefault("status", "queued")
    return mcp.markdown_with_frontmatter(fields, safe_text(content or record.get("summary"))).encode("utf-8")


def graph_title(note):
    value = note.meta.get("title")
    if not bare_title(value, note.id, note.path.stem):
        return value
    heading = next(iter(re.findall(r"^#\s+(.+)$", note.body, re.M)), "")
    return readable_title(note.meta.get("summary"), heading, note.body, fallback="未命名")


def build_knowledge_graph(root, mcp, notes, lineage, conflicts, *, indexed_semantics=None):
    root = Path(root).resolve()
    nodes, edges, known = {}, {}, {}
    aliases = defaultdict(set)

    def add_node(key, ident, path, title, kind, project, sensitivity, status, group, layer="evidence"):
        if status in HISTORICAL_STATUSES or status == "rejected":
            group = "history"
        elif layer != "entity" and sensitivity in {"local-private", "confidential"}:
            group = "restricted"
        nodes[key] = dict(key=key, id=ident, raw_id=ident, path=path, title=title, type=kind, project=project,
                          sensitivity=sensitivity, status=status, color_group=group,
                          color_hex=GRAPH_COLORS[group], degree=0, layer=layer)

    captures = root / "captures"
    capture_paths = (*captures.rglob("*.md"), *captures.rglob("cap_*.json"))
    for note in [*notes, *(Note(path.relative_to(root), {}, "") for path in capture_paths)]:
        relative = note.path.as_posix()
        if relative in known:
            continue
        try:
            graph_note_path(root, relative)
        except (ValueError, RuntimeError):
            continue
        if note.path.parts[0] == "captures":
            try:
                raw = read_graph_note(root, mcp, relative)
                meta, body = mcp.split_frontmatter(raw.decode("utf-8").replace("\r\n", "\n"))
            except (OSError, ValueError):
                continue
            note = Note(note.path, meta, body)
        meta = note.meta
        sensitivity = meta.get("sensitivity")
        if sensitivity == "secret":
            continue
        folder = note.path.parts[0]
        canonical = folder in CANONICAL_DIRS
        kind = meta.get("type") or lineage_role(note.path) or "capture"
        group = ("hub" if kind in {"topic", "hub"} else
                 "inbox" if not canonical else
                 "project" if folder == "projects" or kind == "decision" or relative.startswith("wiki/decisions/") else "core")
        status = meta.get("status") or ("active" if canonical else
                                       "rejected" if relative.startswith("inbox/rejected/") else
                                       "proposed" if folder == "inbox" else "captured")
        add_node(relative, note.id, relative, graph_title(note), kind, meta.get("project"), sensitivity, status,
                 group, "memory" if canonical else "capture" if folder == "captures" else "evidence")
        known[relative] = note
        for alias in (note.id, note.title, note.path.stem, relative.removesuffix(".md")):
            aliases[alias].add(relative)

    for key, item in lineage["nodes"].items():
        if key not in nodes and not item["path"] and item.get("archive_path") in nodes:
            add_node(key, item["id"], None, item["title"], item["type"],
                     nodes[item["archive_path"]]["project"], None, item["status"], "inbox")

    def connect(origin, target, kind, relation=None, evidence=(), *, card=None, inferred=False):
        if origin in nodes and target in nodes and origin != target:
            if kind == "conflict":
                origin, target = sorted((origin, target))
            edge = edges.setdefault((origin, target, kind, relation or ""),
                                    {"from": origin, "to": target, "type": kind})
            if relation:
                edge["relation_type"] = relation
                edge["evidence_refs"] = sorted(set(edge.get("evidence_refs", ())) | set(evidence))
            if card is not None:
                edge["evidence_ids"] = sorted(set(edge.get("evidence_ids", ())) | {nodes[card]["id"]})
                edge["evidence_keys"] = sorted(set(edge.get("evidence_keys", ())) | {card})
                edge["inferred"] = edge.get("inferred", True) and inferred
                endpoint_layers = {nodes[origin]["layer"], nodes[target]["layer"]}
                if "entity" in endpoint_layers:
                    edge["edge_layer"] = "concept" if len(endpoint_layers) == 1 else "evidence"

    for edge in lineage["edges"]:
        origin, target, kind = edge["from"], edge["to"], edge["kind"]
        if kind in {"evidence", "slice", "supersede"}:
            predicate = "supersedes" if kind == "supersede" else "evidenced_by"
            connect(target, origin, "supersedes" if kind == "supersede" else "evidence",
                    predicate, (target, origin))
        elif kind in {"cite", "target"}:
            connect(origin, target, "wikilink")
    for group in conflicts:
        if group.get("type", "policy_conflict") != "policy_conflict":
            continue
        for left, right in combinations(group["items"], 2):
            connect(left["path"], right["path"], "conflict", "contradicts",
                    (left["path"], right["path"]))

    def resolve(ref, origin):
        ref = unquote(ref.split("|", 1)[0].split("#", 1)[0].strip())
        if not ref or ":" in ref or ref.startswith("/") or "\\" in ref:
            return None
        sibling = posixpath.normpath(posixpath.join(posixpath.dirname(origin), ref))
        for value in (sibling, ref):
            for target in (value, value + ".md"):
                if target in known:
                    return target
        matches = aliases.get(ref, ())
        return next(iter(matches)) if len(matches) == 1 else None

    provenance = RootProvenance(root, mcp.split_frontmatter)
    entity_aliases, per_note, declarations = defaultdict(set), defaultdict(dict), {}
    for key, note in known.items():
        node = nodes[key]
        if not (node["layer"] == "memory" and node["status"] == "active"
                or note.path.parts[0] == "sources" and node["status"] in {"active", "captured"}):
            continue
        if indexed_semantics is None:
            declared = memory_semantics.extract(note.meta, node["title"], note.body, note.path, note.id)
        else:
            declared = indexed_semantics.get(key, {})
        declarations[key] = declared.get("relations", [])
        for entity in declared.get("entities", []):
            entity_id = memory_semantics.entity_key(entity)
            if entity_id not in nodes:
                add_node(entity_id, entity["id"], None, entity["name"], "entity", node["project"],
                         node["sensitivity"], "active", "entity", "entity")
                nodes[entity_id].update(entity_type=entity["type"], projects=[], evidence_count=0)
            entry = nodes[entity_id]
            if node["project"] and node["project"] not in entry["projects"]:
                entry["projects"].append(node["project"])
            if len(entry["projects"]) > 1:
                entry["project"] = None
            elif entry["projects"]:
                entry["project"] = entry["projects"][0]
            rank = memory_episodes.LEVELS
            if rank.get(node["sensitivity"], 2) > rank.get(entry["sensitivity"], 2):
                entry["sensitivity"] = node["sensitivity"]
            for alias in {entity["name"], entity["id"]}:
                alias = memory_semantics.identity(alias)
                entity_aliases[alias].add(entity_id)
                per_note[key].setdefault(alias, set()).add(entity_id)

    def resolve_endpoint(ref, key):
        if ref in nodes and nodes[ref]["layer"] == "entity":
            return ref
        ref = ref.removeprefix("memory:")
        if target := resolve(ref, key):
            return target
        alias = memory_semantics.identity(ref.removeprefix("entity:"))
        canonical = memory_semantics.identity(memory_semantics.ALIASES.get(alias, alias))
        matches = per_note[key].get(alias) or entity_aliases.get(alias) or entity_aliases.get(canonical, ())
        return next(iter(matches)) if len(matches) == 1 else None

    def episode_node(project, ref):
        if not isinstance(project, str) or not EVENT_REF.fullmatch(ref):
            return None
        try:
            memory_episodes.identifier(project)
            event = provenance.project_events(project).get(ref)
        except (OSError, ValueError, IndexError):
            return None
        if not event or event["sensitivity"] == "secret":
            return None
        target = f"episode:{project}:{ref}"
        if target not in nodes:
            title = f"会话事件 · {event['kind']}"
            if event.get("origin") != memory_episodes.HARVEST_ORIGIN and event["kind"] != "system_prompt":
                title = readable_title(event["content"], fallback=title)
            add_node(target, target, f"sources/conversations/{project}/{event['session_id']}.jsonl",
                     title, "episode", project, event["sensitivity"], "captured", "inbox", "episode")
            nodes[target]["raw_id"] = ref
        return target

    for key, note in known.items():
        body = CODE.sub("", note.body)
        for ref in (*WIKILINK.findall(body), *MD_LINK.findall(body), *INTERNAL_REF.findall(body)):
            connect(key, resolve(ref, key), "wikilink")
        if note.path.suffix == ".json":
            for field in ("source_path", "source_id"):
                for ref in references(note.meta.get(field)):
                    connect(resolve(ref, key), key, "evidence")
        project = note.meta.get("project")
        for ref in references(note.meta.get("evidence_refs")):
            ref = ref.strip()
            target = resolve(ref.removeprefix("memory:"), key) or episode_node(project, ref)
            connect(key, target, "evidence", "evidenced_by", (ref, key))
        for relation in declarations.get(key, ()):
            predicate = relation["relation_type"]
            origin = resolve_endpoint(relation["from"], key) if "from" in relation else key
            target = key if predicate == "evidenced_by" and relation["to"] in {note.id, key} else resolve_endpoint(relation["to"], key)
            if predicate == "evidenced_by" and origin and not target:
                target = episode_node(project, relation["to"])
            kind = {"supersedes": "supersedes", "contradicts": "conflict",
                    "evidenced_by": "evidence"}.get(predicate, "semantic")
            if origin and target and (nodes[origin]["layer"] == "entity" or nodes[target]["layer"] == "entity"):
                kind = "semantic"
            refs = (key, *relation.get("evidence_refs", ()))
            inference = relation.get("inferred", False) or nodes[key]["layer"] != "memory"
            connect(origin, target, kind, predicate, refs, card=key, inferred=inference)
            for reference in relation.get("evidence_ids", ()):
                if (card := resolve(reference, key)) in declarations and card != key:
                    connect(origin, target, kind, predicate, refs, card=card, inferred=inference)

    entity_evidence = defaultdict(set)
    for (origin, target, _, _), edge in edges.items():
        for key in (origin, target):
            nodes[key]["degree"] += 1
            if nodes[key]["layer"] == "entity":
                entity_evidence[key].update(edge.get("evidence_keys", ()))
    for key, cards in entity_evidence.items():
        nodes[key]["evidence_count"] = len(cards)
    return {"nodes": list(nodes.values()), "edges": [
        edges[key] for key in sorted(edges)
    ], "color_legend": GRAPH_COLORS.copy()}


def conflicts_data(conn):
    groups = conflict_groups(active_canonical(conn))
    for group in groups:
        items = []
        for item in group["items"]:
            body = item["body"]
            preview = body if len(body) <= BODY_PREVIEW_LENGTH else body[:BODY_PREVIEW_LENGTH - 1] + "…"
            items.append({**{key: item[key] for key in CONFLICT_FIELDS}, "body_preview": preview})
        group["items"] = items
    return groups


def web_conflicts(mcp, conn, visible_paths, *, web_approval):
    result = []
    for group in mcp.governance_conflicts(conn, visible_paths, web_approval=web_approval):
        items = [{
            **{key: item.get(key) for key in (*CONFLICT_FIELDS, "status", "created_at")},
            "revision": item["file_hash"], "body_preview": item["body"][:BODY_PREVIEW_LENGTH],
            "excerpt": group["excerpts"].get(item["id"]),
            "can_retire": item["path"].startswith("wiki/") and not governing_rule(item),
        } for item in group["items"]]
        result.append({**{key: value for key, value in group.items() if key not in {"items", "excerpts", "fingerprints"}},
                       "items": items})
    return result


def lineage_canvas(mcp, lineage, conflicts):
    links = [
        *((edge["from"], edge["to"], LINEAGE_RELATIONS[edge["kind"]][2], edge["label"], True)
          for edge in lineage["edges"]),
        *((left["path"], right["path"], "1", "主题冲突 · " + group["topic_key"], False)
          for group in conflicts for left, right in combinations(group["items"], 2)
          if left["path"] in lineage["nodes"] and right["path"] in lineage["nodes"]),
    ]
    files = sorted({file for origin, target, *_ in links for file in (origin, target)})
    node_ids = {file: f"note-{index}" for index, file in enumerate(files)}
    roles = {"source": (0, "原始来源"), "capture": (1, "采集切片"), "proposal": (2, "提案"), "memory": (3, "正式记忆")}
    rows = Counter()
    nodes = []
    for file in files:
        note = lineage["nodes"][file]
        column, role = roles[note["layer"]]
        destination = note["path"] or note["archive_path"]
        label = "打开原笔记" if note["path"] else "打开归档记忆"
        link = mcp.obsidian_wikilink(destination, label) if destination else ""
        text = f"**{role} · {plain(note['type'])}**\n\n### {plain(note['title'])}\n\n{plain(note['summary'])}\n\n{link}"
        nodes.append({"id": node_ids[file], "type": "text", "text": text, "x": column * 460,
                      "y": rows[column] * 270, "width": 365, "height": 230})
        rows[column] += 1
    edges = [
        {"id": f"edge-{index}", "fromNode": node_ids[origin], "toNode": node_ids[target],
         "color": color, "label": label, "toEnd": "arrow" if directed else "none"}
        for index, (origin, target, color, label, directed) in enumerate(links)
    ]
    return json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent=2) + "\n"


def bases_table(title, columns):
    order = ", ".join(["file.name", *(f"note.{column}" for column in columns.split())])
    return f"""  - type: table
    name: "{title}"
    order: [{order}]
"""


def bases_view(filter_yaml, title, columns):
    return f"""filters:
  and:
    - not:
        - 'file.inFolder("obsidian")'
{filter_yaml}
views:
{bases_table(title, columns)}"""


def governance_alerts_base(stale):
    def match_paths(group, indent):
        # Encode both the Bases string literal and its containing YAML scalar.
        for note, _ in sorted(group, key=lambda entry: entry[0].path):
            expression = f"file.path == {json.dumps(note.path.as_posix(), ensure_ascii=False)}"
            yield " " * indent + "- " + json.dumps(expression, ensure_ascii=False)

    filters = """    - or:
        - 'status == "proposed"'
        - 'topic_key != null'"""
    matches = (line for group in stale.values() for line in match_paths(group, 8))
    columns = "title status project type sensitivity authority_level topic_key updated_at last_validated_at"
    base = bases_view("\n".join([filters, *matches]), "Governance Alerts", columns)
    for key, group in stale.items():
        if group:
            base += bases_table(STALE_GROUPS[key], columns)
            base += "\n".join(["    filters:", "      or:", *match_paths(group, 8)]) + "\n"
    return base


def private_directory(path):
    if path.is_symlink():
        raise ValueError(f"Obsidian directory cannot be a symbolic link: {path.name}")
    path.mkdir(exist_ok=True, mode=0o700)
    return path


def read_config(path, default):
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"Obsidian settings cannot be a symbolic link: {path.name}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    if isinstance(default, list):
        if not isinstance(data, list) or not all(isinstance(value, str) for value in data):
            raise ValueError(f"Obsidian settings must be a JSON array of plugin IDs: {path.name}")
    elif not isinstance(data, dict):
        raise ValueError(f"Obsidian settings must be a JSON object: {path.name}")
    return data


def hub_group(items):
    return next((item for item in items if isinstance(item, dict)
                 and item.get("type") == "group" and item.get("title") == "Agent Memory Hub"), None)


def bookmark_paths(group):
    return {str(item.get("path")) for item in group["items"] if isinstance(item, dict) and item.get("type") == "file"}


def sync_plugin_assets(root, directory):
    source = root / "integrations/obsidian-plugin"
    private_directory(directory)
    private_directory(directory / PLUGIN_DIR.parent)
    plugin_dir = private_directory(directory / PLUGIN_DIR)
    # Publish the manifest last, after both assets are in place.
    assets = [(plugin_dir / name, (source / name).read_bytes()) for name in PLUGIN_FILES]
    for destination, _ in assets:
        if destination.is_symlink():
            raise ValueError(f"Obsidian plugin file cannot be a symbolic link: {destination.name}")
        if destination.exists() and not destination.is_file():
            raise ValueError(f"Obsidian plugin asset must be a regular file: {destination.name}")
    for destination, content in assets:
        if not destination.is_file() or destination.read_bytes() != content:
            private_write(destination, content)


def configure(root, force_colors):
    directory = private_directory(root / ".obsidian")
    graph_path = directory / "graph.json"
    bookmarks_path = directory / "bookmarks.json"
    graph = read_config(graph_path, {})
    bookmarks = read_config(bookmarks_path, {"items": []})
    enabled = read_config(directory / COMMUNITY_PLUGINS, [])
    items = bookmarks.setdefault("items", [])
    if not isinstance(items, list):
        raise ValueError("Obsidian bookmark items must be a list")
    group = hub_group(items)
    now = int(time.time() * 1000)
    if group is None:
        group = {"type": "group", "title": "Agent Memory Hub", "ctime": now, "items": []}
        items.append(group)
    if not isinstance(group.setdefault("items", []), list):
        raise ValueError("Agent Memory Hub bookmark items must be a list")
    existing = bookmark_paths(group)
    missing = [f"obsidian/{name}" for name in VIEWS if f"obsidian/{name}" not in existing]
    if missing:
        group["items"].extend({"type": "file", "ctime": now, "path": path} for path in missing)
        private_write(bookmarks_path, json.dumps(bookmarks, ensure_ascii=False, indent=2) + "\n")
    if force_colors or not graph.get("colorGroups"):
        groups = [{"query": query, "color": {"a": 1, "rgb": rgb}} for query, rgb in COLORS]
        if graph.get("colorGroups") != groups:
            graph["colorGroups"] = groups
            private_write(graph_path, json.dumps(graph, ensure_ascii=False, indent=2) + "\n")

    sync_plugin_assets(root, directory)
    if PLUGIN_ID not in enabled:
        enabled.append(PLUGIN_ID)
        private_write(directory / COMMUNITY_PLUGINS, json.dumps(enabled, ensure_ascii=False, indent=2) + "\n")


def gitignore_protected(root):
    paths = [*CONFIG_PROBES, *(f"obsidian/{name}" for name in VIEWS)]
    try:
        result = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"], cwd=root,
            input="\0".join(paths) + "\0", capture_output=True, text=True, encoding="utf-8", check=False,
        )
    except OSError:
        return False
    return result.returncode == 0 and set(result.stdout.rstrip("\0").split("\0")) == set(paths)


def status(root, mcp, notes=None):
    root = Path(root).resolve()
    notes = vault_notes(root, mcp) if notes is None else notes
    directory = root / ".obsidian"
    try:
        colors = read_config(directory / "graph.json", {}).get("colorGroups")
    except (ValueError, OSError):
        colors = None
    try:
        items = read_config(directory / "bookmarks.json", {}).get("items")
        group = hub_group(items) if isinstance(items, list) else None
        bookmarks = bool(group and isinstance(group.get("items"), list)
                         and {f"obsidian/{name}" for name in VIEWS} <= bookmark_paths(group))
    except (ValueError, OSError):
        bookmarks = False
    try:
        plugin_enabled = PLUGIN_ID in read_config(directory / COMMUNITY_PLUGINS, [])
    except (ValueError, OSError):
        plugin_enabled = False
    plugin_dir = directory / PLUGIN_DIR
    plugin_installed = (
        not any(path.is_symlink() for path in (directory, plugin_dir.parent, plugin_dir))
        and all((plugin_dir / name).is_file() and not (plugin_dir / name).is_symlink() for name in PLUGIN_FILES)
    )
    views = root / "obsidian"
    synced = not views.is_symlink() and all(
        (views / name).is_file() and not (views / name).is_symlink() for name in VIEWS
    )
    return {
        "plugin_version": PLUGIN_VERSION,
        "obsidian_dir_present": directory.is_dir(),
        "views_synced": synced,
        "graph_color_groups": len(colors) if isinstance(colors, list) else 0,
        "bookmarks_configured": bookmarks,
        "plugin_installed": plugin_installed,
        "plugin_enabled_in_config": plugin_enabled,
        "active_count": len(active_notes(notes)),
        "pending_proposals_count": len(pending_notes(notes, "proposals")),
        "needs_review_count": len(pending_notes(notes, "needs-review")),
        "gitignore_protected": gitignore_protected(root),
    }


def review_data(conn, mcp, note, rows_by_path, active_paths, pools):
    meta = note.meta
    path = note.path.as_posix()
    row = rows_by_path.get(path)
    return {
        "id": note.id, "path": path, "title": note.title,
        "type": meta.get("type") or "source", "project": str(meta.get("project") or ""),
        "sensitivity": meta.get("sensitivity") or "confidential",
        "summary": row["summary"] if row else "",
        "similar": similar_memories(conn, mcp, note, active_paths, pools) if row else [],
    }


def review_evidence(note, notes_by_path, notes_by_id, source):
    meta = note.meta
    refs = [source.get("source_path") or meta.get("source_path") or meta.get("source_id"),
            *references(meta.get("evidence_refs"))]
    evidence = {}
    for ref in refs:
        if not isinstance(ref, str) or not (ref := ref.strip()):
            continue
        match = notes_by_path.get(ref)
        if match is None:
            candidates = notes_by_id.get(ref.removeprefix("memory:"), ())
            if len(candidates) == 1:
                match = candidates[0]
        path = match.path.as_posix() if match and match.path != note.path else None
        evidence[path or ref] = {"title": match.title if path else ref, "path": path}
    return list(evidence.values())


def approval_path(root, resolve_approval_target, path, meta):
    try:
        if meta.get("conflict_resolution") is True and "retained_memory" in meta:
            retained = json.loads(meta["retained_memory"])
            return retained.get("path") if isinstance(retained, dict) else None
        directory = resolve_approval_target(None, meta.get("type") or "knowledge_node")
        return (directory.relative_to(root) / Path(path).name).as_posix()
    except (TypeError, ValueError):
        return None


def event_time(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def project_snapshot(root, active, proposals):
    reg = memory_projects.registry(root)
    counts = Counter(row["project"] for row in active if row["layer"] == "personal" and row["project"])
    pending = Counter(row["project"] for row in proposals)
    drift = Counter(row["project"] for row in active if reg and row["project"] and row["project"] != "global"
                    and row["project"].casefold() not in reg.aliases)
    projects = []
    if reg:
        for entry in reg.document["projects"]:
            name = entry["id"]
            projects.append({
                "id": name, "roots": entry["roots"], "aliases": entry.get("aliases", []),
                "confirmed_by": entry["confirmed_by"], "confirmed_at": entry["confirmed_at"],
                "active_count": counts[name], "proposal_count": pending[name],
            })
    return {
        "configured": bool(reg), "auto_register": bool(reg and reg.automatic),
        "ignored_roots": [str(path) for path in reg.ignored] if reg else [],
        "projects": projects,
        "unregistered_projects": [
            {"project": name, "active_count": count} for name, count in sorted(drift.items())
        ],
    }


def has_pointers(pack):
    if references(pack.get("pack_reference_ids")):
        return True
    summary = pack.get("filtered_summary")
    compacted = summary.get("budget_compacted_count") if isinstance(summary, dict) else None
    if type(compacted) is int and compacted > 0:
        return True
    items = pack.get("delivery_items", pack.get("items"))
    return isinstance(items, list) and any(
        isinstance(item, dict) and item.get("render_kind") in ("compact", "reference", "pointer")
        for item in items
    )


def recall_stats(root):
    counts, latest, agents, seen = Counter(), {}, Counter(), set()
    summary = dict(total_packs=0, rules_blocked_count=0, pointer_packs_count=0, receipt_capable_count=0)
    byte_total = measured = 0
    for pack in pack_records(root):
        if (not pack.get("delegation_jti") and not pack.get("worker") and pack.get("entry_point") != "delegated"
                and pack.get("tool", "context_pack") in ("context_pack", "memory.context_pack")):
            summary["total_packs"] += 1
            if pack.get("action") == "reload_required" or pack.get("rules_incomplete_reasons"):
                summary["rules_blocked_count"] += 1
            summary["pointer_packs_count"] += has_pointers(pack)
            summary["receipt_capable_count"] += pack.get("receipt_capable") is True
            size = pack.get("content_bytes")
            if type(size) is int and size >= 0:
                byte_total += size
                measured += 1
        if pack["pack_id"] in seen:
            continue
        seen.add(pack["pack_id"])
        agent = pack.get("agent")
        agents[agent if isinstance(agent, str) and agent else ""] += 1
        timestamp = pack.get("created_at")
        stamp = event_time(timestamp)
        for ident in set(references(pack.get("source_ids"))):
            counts[ident] += 1
            if stamp is not None and (ident not in latest or stamp > latest[ident][0]):
                latest[ident] = (stamp, timestamp)
    summary["avg_content_bytes"] = byte_total // measured if measured else None
    return counts, {ident: timestamp for ident, (_, timestamp) in latest.items()}, agents, summary


def timeline_data(mcp, rows_by_path, lineage):
    metadata = {path: json.loads(row["evidence_meta"] or "{}") for path, row in rows_by_path.items()}
    by_id = {row["id"]: row for row in rows_by_path.values()}

    def event(row, timestamp, kind, detail=""):
        return {**{field: row[field] for field in ("id", "path", "title", "project")},
                "timestamp": timestamp, "kind": kind, "detail": detail}

    def events():
        for path, row in rows_by_path.items():
            for kind in ("created", "approved", "recalled", "expired"):
                if timestamp := metadata[path].get(f"{kind}_at"):
                    yield event(row, timestamp, kind)
            if row["updated_at"]:
                yield event(row, row["updated_at"], "updated")
        for edge in lineage["supersessions"]:
            new_path, old_path = edge["new_path"], edge["old_path"]
            if new_path in metadata and old_path in metadata:
                row = rows_by_path[old_path]
                timestamp = (metadata[old_path].get("superseded_at") or metadata[new_path].get("approved_at")
                             or row["updated_at"])
                yield event(row, timestamp, "superseded", edge["new_id"])
        for feedback in memory_feedback.feedback_events(mcp.ROOT):
            if feedback["actor_kind"] != "telemetry" and (row := by_id.get(feedback["memory_id"])) is not None:
                yield event(row, feedback.get("updated_at"), "feedback", feedback["signal"])

    dated = ((stamp, item) for item in events() if (stamp := event_time(item["timestamp"])) is not None)
    return [item for _, item in nlargest(100, dated, key=lambda entry: entry[0])]


def data(root, mcp, resolve_approval_target, *, repo=None, include_graph=False, web_approval=False, derived=None):
    """Local human snapshot. The per-agent list describes policy decisions."""
    root = Path(root).resolve()
    with vault_lock(root):
        if include_graph:
            mcp._refresh_index()
        else:
            mcp.refresh_index()
        notes = vault_notes(root, mcp)
        with closing(mcp.connect_db()) as conn:
            repo_root = mcp.resolve_anchor_repo(repo, git_root=False) if repo is not None else root
            return data_snapshot(root, mcp, conn, notes, resolve_approval_target, repo_root,
                                 include_graph=include_graph, web_approval=web_approval, derived=derived)


def overlay_snapshot(root, mcp):
    settings = memory_overlay.status(root, mcp.yaml_like_load)
    path = settings["team_vault_path"] or None
    with memory_overlay.index(root, mcp.yaml_like_load, mcp.init_db, mcp.index_file) as (conn, blocked):
        items = [] if conn is None else [
            {**dict(row), "layer": "team", "stale_warning": None, "flagged": False,
             "topic_key": json.loads(row["evidence_meta"] or "{}").get("topic_key")}
            for row in conn.execute(f"""
                SELECT {", ".join(NOTE_FIELDS)}, authority_level, updated_at, last_validated_at,
                       summary, evidence_meta FROM memories WHERE status = 'active' ORDER BY path
            """)
        ]
    for item in items:
        del item["evidence_meta"]
    return {"attached": settings["enabled"], "team_vault_path": path,
            "team_memory_count": len(items), "team_firewall_blocked": blocked}, items


def health_facets(meta):
    def day(key):
        stamp = event_time(meta.get(key))
        return stamp.date() if stamp is not None else None

    validated = day("last_validated_at")
    reference = validated or day("observed_at") or day("created_at") or day("updated_at")
    today = date.today()
    kind = meta.get("verification_kind")
    if (validated and validated <= today) or kind == "tool_observed":
        verification = "verified"
    elif kind == "inferred" or (meta.get("authority_level") or meta.get("authority")) == "inferred":
        verification = "inferred"
    else:
        verification = "unverified"
    return {"age_days": (today - reference).days if reference and reference <= today else None,
            "verification": verification}


def optional_web_section(errors, name, fallback, build):
    try:
        return build()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        logging.getLogger(__name__).warning("Console section %s failed (%s)", name, type(exc).__name__)
        errors[name] = True
        return fallback


def data_snapshot(root, mcp, conn, notes, resolve_approval_target, repo_root, *,
                  include_graph=False, web_approval=False, derived=None):
    rows_by_path = {row["path"]: row for row in conn.execute(
        """SELECT id, path, title, type, project, sensitivity, status, scope, agent_visibility,
                  authority_level, updated_at, last_validated_at, summary, evidence_meta FROM memories
           ORDER BY path"""
    )}
    if include_graph:
        visible = []
        for note in notes:
            try:
                graph_note_path(root, note.path.as_posix())
            except (ValueError, RuntimeError):
                continue
            if note.meta.get("sensitivity") != "secret":
                visible.append(note)
        notes = visible
        paths = {note.path.as_posix() for note in notes}
        rows_by_path = {path: row for path, row in rows_by_path.items() if path in paths}
    active_by_path = {note.path.as_posix(): note for note in active_notes(notes)}
    active_paths = set(active_by_path)
    active_rows = [rows_by_path[path] for path in sorted(active_paths & rows_by_path.keys())
                   if rows_by_path[path]["status"] == "active"]
    hygiene = active_hygiene(conn, mcp, (active_by_path[row["path"]] for row in active_rows), repo_root)
    recalled, last_recalled, packs_by_agent, pack_summary = recall_stats(root)
    active = [
        {**{field: row[field] for field in NOTE_FIELDS},
         **{field: row[field] for field in ("authority_level", "updated_at", "last_validated_at", "summary")},
         "layer": "personal", "pack_id": active_by_path[row["path"]].meta.get("pack_id"),
         **({"pack_pin": active_by_path[row["path"]].meta.get("pack_pin") is True} if include_graph else {}),
         "stale_group": stale_group(active_by_path[row["path"]].meta),
         "topic_key": json.loads(row["evidence_meta"] or "{}").get("topic_key"),
         "recall_count": recalled[row["id"]], "last_recalled_at": last_recalled.get(row["id"]),
         **health_facets(active_by_path[row["path"]].meta), **hygiene[row["path"]]}
        for row in active_rows
    ]
    overlay, team_items = overlay_snapshot(root, mcp)
    active.extend(team_items)
    levels = Counter(item["sensitivity"] for item in active)
    agents = agents_data(root, mcp)
    exposure = {}
    for agent in agents:
        items = [{**{field: row[field] for field in NOTE_FIELDS}, "access": mcp.authorize(row, agent["id"])}
                 for row in active_rows]
        decisions = Counter(item["access"] for item in items)
        exposure[agent["id"]] = {
            **{f"{access}_count": decisions[access] for access in ("allow", "reference", "deny")},
            "items": items,
        }

    pools = {}
    tier_pool = list(governance_pool(conn))
    lineage = lineage_data(mcp, notes)
    sources = {edge["node_path"]: edge for edge in lineage["evidence"]}
    notes_by_path = {note.path.as_posix(): note for note in notes}
    notes_by_id = defaultdict(list)
    for note in notes:
        notes_by_id[note.id].append(note)

    proposals = []
    pending = pending_notes(notes, "proposals")
    pending_paths = {note.path.as_posix() for note in pending}
    review_notes = {path: notes_by_path[path] for path in active_paths | pending_paths}
    owner_pools = {}
    peer_fields = ("id", "path", "type", "title")
    for note in pending:
        meta = note.meta
        path = note.path.as_posix()
        agent = str(meta.get("proposed_by") or "codex")
        if agent not in owner_pools:
            visible = list(local_review_pool(conn, mcp, review_notes, agent))
            owner_pools[agent] = ([card for card in visible if card["path"] in active_paths],
                                  [card for card in visible if card["path"] in pending_paths])
        active_pool, pending_pool = owner_pools[agent]
        row = rows_by_path.get(path)
        source = {**meta, "id": note.id, "path": path, "title": note.title, "body": note.review_text}
        active_matches = []
        pending_matches = []
        if row is not None and row["sensitivity"] != "secret":
            active_matches = rank_similar(active_pool, source, limit=None, include_subject=True, review=True)
            pending_matches = rank_similar(pending_pool, source, include_subject=True, review=True, pending=True)
        subject_conflicts = [{key: card[key] for key in peer_fields}
                             for card in active_matches if card["relation"] == "possible_conflict"]
        try:
            peers = topic_conflicts(meta, tier_pool)
        except ValueError:
            peers = None
        tier, risk_reasons = proposal_risk(conn, mcp, meta, note.review_text, tier_pool, conflicts=peers)
        parts = proposal_sections(meta, note.body)
        proposals.append({
            "id": note.id, "path": path, "title": note.title, "type": meta.get("type") or "source",
            "project": str(meta.get("project") or ""), "sensitivity": meta.get("sensitivity") or "confidential",
            "summary": row["summary"] if row else "", "proposal_key": note.path.stem,
            "similar": [{key: card[key] for key in peer_fields} for card in active_matches
                        if {"content", "reference"}.intersection(card["signals"])],
            "similar_pending": [{key: card[key] for key in peer_fields} for card in pending_matches],
            "review_summary": (parts["summary"] or parts["detail"])[:700],
            "approval_target": approval_path(root, resolve_approval_target, note.path, meta),
            "evidence": review_evidence(note, notes_by_path, notes_by_id, sources.get(path, {})),
            "tier": tier, "risk_reasons": risk_reasons,
            "topic_peers": [{field: peer[field] for field in NOTE_FIELDS}
                            for peer in peers or () if peer["path"] in active_paths
                            and peer["sensitivity"] != "secret"] + subject_conflicts,
            "authority_level": meta.get("authority_level") or meta.get("authority") or "trusted_source",
            "proposed_by": meta.get("proposed_by"), "created_at": meta.get("created_at"),
        })

    captures = []
    for note in pending_notes(notes, "needs-review"):
        entry = review_data(conn, mcp, note, rows_by_path, active_paths, pools)
        source = sources.get(entry["path"], {})
        captures.append({
            **entry, "captured_by": note.meta.get("captured_by"), "captured_at": note.meta.get("captured_at"),
            "source_id": source.get("source_id") or note.meta.get("source_id"),
            "source_path": source.get("source_path"),
            "evidence": review_evidence(note, notes_by_path, notes_by_id, source),
        })

    errors = {}
    if include_graph:
        revisions = dict(conn.execute("SELECT path, file_hash FROM files ORDER BY path"))
        for proposal in proposals:
            proposal["revision"] = revisions.get(proposal["path"])
        conflict_inputs = tuple((path, revisions.get(path)) for path in sorted(rows_by_path)
                                if rows_by_path[path]["status"] in {"active", "proposed"})

        def build_conflicts():
            return web_conflicts(mcp, conn, rows_by_path, web_approval=web_approval)

        conflicts = optional_web_section(errors, "conflicts", [], lambda: derived(
            "conflicts", (web_approval, conflict_inputs), build_conflicts,
        ) if derived else build_conflicts())
    else:
        conflicts = conflicts_data(conn)
    conflict_peers = defaultdict(set)
    for group in conflicts:
        active_group = {card["path"] for card in group["items"] if card.get("status") == "active"}
        for card in group["items"]:
            conflict_peers[card["path"]].update(active_group)
    for proposal in proposals:
        excluded = conflict_peers[proposal["path"]] | {peer["path"] for peer in proposal["topic_peers"]}
        replacements = set(replacement_refs(notes_by_path[proposal["path"]].meta))
        excluded.update(replacements)
        proposal["similar"] = [peer for peer in proposal["similar"]
                               if peer["path"] not in excluded and peer["id"] not in replacements][:3]
    tiers = Counter(item["tier"] for item in proposals)
    emergency = mcp.emergency_state()
    flagged = sum(item["flagged"] for item in active)
    vault_status = status(root, mcp, notes)
    dashboard_updated_at = None
    if vault_status["views_synced"]:
        try:
            modified = (root / "obsidian/Dashboard.md").stat().st_mtime
            dashboard_updated_at = datetime.fromtimestamp(modified, timezone.utc).isoformat(timespec="seconds")
        except FileNotFoundError:
            pass
    snapshot = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "emergency": emergency,
        "action_summary": {
            "pending_by_tier": {tier: tiers[tier] for tier in ("L1", "L2", "L3")},
            "conflicts_count": len(conflicts), "flagged_count": flagged, "emergency_mode": emergency["mode"],
            **({"conflicts_by_type": dict(Counter(item["type"] for item in conflicts))} if include_graph else {}),
        },
        "vault_status": vault_status, "overlay": overlay,
        "project_registry": optional_web_section(
            errors, "project_registry", None, lambda: project_snapshot(root, active, proposals)),
        "telemetry": {
            "pack_summary": pack_summary,
            "packs_by_agent": dict(packs_by_agent),
            "source_notes": sum(note.path.parts[0] in {"captures", "sources"} for note in notes),
            "dashboard_updated_at": dashboard_updated_at,
        },
        "counts": {
            "active": len(active), "proposals": len(proposals), "captures": len(captures),
            "stale": sum(bool(item["stale_warning"]) for item in active),
            "flagged": flagged,
            "by_sensitivity": {level: levels[level] for level in dict.fromkeys([*mcp.SENSITIVITY_ORDER, *levels])},
        },
        "agents": agents, "exposure_by_agent": exposure,
        "proposals": proposals, "captures": captures, "active_memories": active, "lineage": lineage,
        "conflicts": conflicts, "timeline": timeline_data(mcp, rows_by_path, lineage),
        "diagnostics": governance_diagnostics(root, mcp, conn, proposals, captures, conflicts, hygiene,
                                               include_rates=include_graph),
    }
    if include_graph:
        snapshot["retrieval"] = memory_embeddings.status(conn, memory_embeddings.runtime(root))

        def build_graph():
            semantics = {row["path"]: json.loads(row["evidence_meta"] or "{}") for row in conn.execute(
                "SELECT path, evidence_meta FROM memories WHERE sensitivity <> 'secret'")}
            return build_knowledge_graph(root, mcp, notes, lineage, conflicts, indexed_semantics=semantics)

        graph_inputs = (tuple((note.path.as_posix(), revisions.get(note.path.as_posix()) or
                              memory_episodes.digest(json.dumps([note.meta, note.body], default=str))) for note in notes),
                        lineage, conflicts)
        snapshot["graph"] = optional_web_section(
            errors, "graph", {"nodes": [], "edges": [], "color_legend": {}},
            lambda: derived("graph", graph_inputs, build_graph) if derived else build_graph(),
        )
        snapshot["section_errors"] = errors
    return snapshot


def simulate_pack(mcp, args):
    request = {
        "agent": args.agent, "task": args.task, "project": args.project, "cwd": args.cwd,
        "budget_tokens": args.budget, "task_id": args.task_id, "explain": True, "record_log": False,
        "strict_read": True,
    }
    if args.delegation_sensitivity is None:
        return mcp.context_pack(request, local_preview=True)
    # Resolve aliases before comparing the preview claims with the normalized request.
    request = memory_projects.normalize(mcp.ROOT, request, register=False)
    project = mcp.read_scope(request)
    worker = "obsidian-preview"
    memory_delegation.validate_scope(worker, project or None, args.task_id)
    preview = {
        "parent": mcp.delegation_parent(args.agent), "worker": worker,
        "max_sensitivity": args.delegation_sensitivity, "project": project or None,
        "task_id": args.task_id, "write_mode": "none",
    }
    # Bind local, request-scoped claims without signing or issuing a token.
    state = memory_delegation.active.set(preview)
    try:
        return mcp.context_pack(request, local_preview=True)
    finally:
        memory_delegation.active.reset(state)


def inspect_note(root, mcp, resolve_approval_target, id_or_path, *, repo=None):
    root = Path(root).resolve()
    supplied = Path(id_or_path)
    if supplied.is_absolute():
        if not supplied.is_relative_to(root):
            return {"found": False}
        supplied = supplied.relative_to(root)
    with vault_lock(root):
        mcp._refresh_index()
        with closing(mcp.connect_db()) as conn:
            row = conn.execute(
                "SELECT * FROM memories WHERE path = ? OR id = ? ORDER BY path != ? LIMIT 1",
                (supplied.as_posix(), id_or_path, supplied.as_posix()),
            ).fetchone()
            if row is None:
                return {"found": False}

            ident, path = row["id"], row["path"]
            evidence = json.loads(row["evidence_meta"] or "{}")
            repo_root = mcp.resolve_anchor_repo(repo, git_root=False) if repo is not None else root
            anchors = mcp.probe_anchors(evidence, repo_root)
            feedback = conn.execute(
                "SELECT helpful, misleading FROM memory_feedback WHERE memory_id = ?", (ident,),
            ).fetchone()
            conflicts = [peer for group in conflict_groups(active_canonical(conn))
                         if path in {item["path"] for item in group["items"]}
                         for peer in group["items"] if peer["path"] != path]
            notes = vault_notes(root, mcp)
            lineage = lineage_data(mcp, notes)
            recalled, last_recalled, _, _ = recall_stats(root)
            result = {
                **{field: row[field] for field in NOTE_FIELDS}, "found": True, "status": row["status"],
                "topic_key": evidence.get("topic_key"),
                "agent_visibility": [{"agent": agent["id"], "role": agent["role"],
                                      "access": mcp.authorize(row, agent["id"])}
                                     for agent in agents_data(root, mcp)],
                "recall_count": recalled[ident], "last_recalled_at": last_recalled.get(ident),
                "feedback": mcp.feedback_metadata(*(feedback or (0, 0)))["feedback"],
                "anchor_missing": anchors.get("anchor_missing", []),
                "anchor_invalid": anchors.get("invalid_anchors", []),
                "conflict_with": [{field: peer[field] for field in ("id", "path", "title")} for peer in conflicts],
                "lineage": {
                    "supersedes": lineage_neighbors(lineage, path, "new", "old"),
                    "superseded_by": lineage_neighbors(lineage, path, "old", "new"),
                    "source_path": next((edge["source_path"] for edge in lineage["evidence"]
                                         if edge["node_path"] == path), None),
                },
            }
            if row["status"] == "proposed" and Path(path).parent == Path("inbox/proposals"):
                meta = next((note.meta for note in notes if note.path.as_posix() == path), {"type": row["type"]})
                result["proposal_key"] = Path(path).stem
                result["approval_target"] = approval_path(root, resolve_approval_target, path, meta)
            return result


def lineage_neighbors(lineage, path, origin, target):
    return [{field: edge[f"{target}_{field}"] for field in ("id", "path", "title")}
            for edge in lineage["supersessions"] if edge[f"{origin}_path"] == path]


def sync_views(root, mcp, configure_vault=False, force_colors=False, *, repo=None):
    root = Path(root).resolve()
    with vault_lock(root):
        directory = private_directory(root / "obsidian")
        if directory.stat().st_mode & 0o777 != 0o700:
            directory.chmod(0o700)
        mcp.refresh_index()
        notes = vault_notes(root, mcp)
        active = active_notes(notes)
        with closing(mcp.connect_db()) as conn:
            repo_root = mcp.resolve_anchor_repo(repo, git_root=False) if repo is not None else root
            hygiene = active_hygiene(conn, mcp, active, repo_root)
            stale = stale_notes(active, hygiene)
            dashboard_content = dashboard(
                root, mcp, conn, active, pending_notes(notes, "proposals"), pending_notes(notes, "needs-review"),
                hygiene, stale,
            )
            lineage = lineage_data(mcp, notes)
            canvas_content = lineage_canvas(mcp, lineage, conflicts_data(conn))
        views = {
            "Dashboard.md": dashboard_content,
            "Lineage-Graph.md": lineage_graph(mcp, active, lineage),
            "Lineage.canvas": canvas_content,
            "Active-Memories.base": bases_view(
                """    - 'status == "active"'""", "Active Canonical Memories",
                "title project type sensitivity authority_level topic_key updated_at",
            ),
            "Review-Inbox.base": bases_view(
                """    - 'status == "proposed"'
    - or:
        - 'file.inFolder("inbox/proposals")'
        - 'file.inFolder("inbox/needs-review")'""", "Pending Review Queue",
                "title project type sensitivity proposed_by topic_key created_at",
            ),
            "Governance-Alerts.base": governance_alerts_base(stale),
        }
        for name, content in views.items():
            path = directory / name
            if path.is_symlink():
                raise ValueError(f"Obsidian view cannot be a symbolic link: {name}")
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                private_write(path, content)
        plugin_dir = root / ".obsidian" / PLUGIN_DIR
        if configure_vault:
            configure(root, force_colors)
        elif plugin_dir.exists() or plugin_dir.is_symlink():
            sync_plugin_assets(root, root / ".obsidian")
        return status(root, mcp, notes)


def add_parser(groups):
    obsidian = groups.add_parser("obsidian", help="Build and inspect local Obsidian governance views")
    sub = obsidian.add_subparsers(dest="action", required=True)
    sync = sub.add_parser("sync", help="Rebuild the gitignored Obsidian views")
    sync.add_argument("--configure-vault", action="store_true", help="Install the desktop plugin and add graph colors and Hub bookmarks")
    sync.add_argument("--force-colors", action="store_true", help="Replace graph colors when configuring the vault")
    sub.add_parser("status", help="Report view, vault configuration, and inbox status as JSON")
    sub.add_parser("backfill-titles", help="Populate missing titles in local capture records")
    data_parser = sub.add_parser("data", help="Emit the local desktop governance console data as JSON")
    simulate = sub.add_parser("simulate-pack", help="Explain a context pack without recording a recall")
    simulate.add_argument("--agent", required=True)
    simulate.add_argument("--task", required=True)
    simulate.add_argument("--project")
    simulate.add_argument("--cwd")
    simulate.add_argument("--budget", type=int, default=6000)
    simulate.add_argument("--task-id")
    simulate.add_argument("--delegation-sensitivity", choices=memory_delegation.LEVELS)
    simulate.add_argument("--json", action="store_true")
    inspect = sub.add_parser("inspect", help="Report a memory or proposal's governance metadata as JSON")
    inspect.add_argument("id_or_path")
    inspect.add_argument("--json", action="store_true")
    review = sub.add_parser("review-item", help="Open one Studio draft by exact ID or path")
    review.add_argument("id_or_path")
    review.add_argument("--json", action="store_true")
    for parser in (sync, data_parser, inspect):
        parser.add_argument("--repo", help="Repository directory for anchor checks (defaults to the vault)")
