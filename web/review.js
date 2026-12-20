import {plainSummary, safeMarkupUrl} from "./markdown.js";
import {diffView} from "./studio.js";

const RULE = ["约束召回后的行为与权限边界。", "核对触发条件、适用范围、允许与禁止的行为，以及明确的例外。"];
const PROCEDURE = ["在重复任务中召回经过审阅的操作步骤。", "核对前置条件、操作顺序、验证命令和失败恢复方式。"];
const GUIDANCE = {
    hard_rule: RULE,
    project_rule: RULE,
    rule: RULE,
    preference: ["在匹配场景中调整默认行为。", "核对偏好是否得到确认、触发条件是否过宽，以及可以例外的情形。"],
    decision: ["在同类任务中沿用已作出的取舍。", "核对最终选型、权衡前提、适用边界及被替代的记忆。"],
    pitfall: ["遇到相似故障信号时召回避坑动作。", "核对故障现象、根因、修复条件和验证证据。"],
    runbook: PROCEDURE,
    procedural: PROCEDURE,
    profile: ["在相关任务中召回可用的个人或工作背景。", "核对事实是否仍有效、是否必要，以及敏感度和可见范围。"],
    fact: ["在相关任务中召回可核查的事实。", "核对来源、观测时间、适用范围和失效条件。"],
    knowledge_node: ["在主题相关任务中补充可复用的知识。", "核对结论、依据、适用边界，以及推断和事实的区分。"],
};
const DETAIL = {
    hard_rule: "行为边界与例外", project_rule: "行为边界与例外", rule: "行为边界与例外",
    preference: "偏好细则与例外", decision: "取舍与适用边界", pitfall: "故障、根因与修复",
    runbook: "前置条件、步骤与验证", procedural: "前置条件、步骤与验证",
    profile: "背景与适用范围", fact: "事实与适用范围", knowledge_node: "依据与适用边界",
};
const VERIFICATION = {
    tool_observed: "工具结果已观测", verified: "已验证", inferred: "根据材料推断",
    human_confirmed: "人工确认", user_confirmed: "用户确认", unverified: "待核验",
    legacy_unchecked: "未记录核验", manual: "人工验证",
};
const EDIT_FIELDS = {
    title: "标题", type: "类型", project: "所属项目（留空为全局）",
    applies_when: "召回与适用条件", summary: "摘要", detail: "正文",
};

export function suggestAppliesWhen(title, summary, detail) {
    const source = plainSummary(summary || detail || "", 240);
    const match = source.match(/(?:适用(?:于|场景|范围|条件)|当[^，。；！？]{4,60}时|遇到[^，。；！？]{4,50}时)[^。；！？]{0,80}/u);
    if (match) return match[0].trim().replace(/[。；，]+$/u, "");
    const first = source.split(/[。！？\n]/u)[0]?.trim() || "";
    const subject = (title || "").replace(/^(?:决策|偏好|规则|避坑|流程)[：:\s]+/u, "").trim();
    if (subject && first && !first.includes(subject)) return `涉及「${subject}」且需要处理「${first.slice(0, 60)}」相关任务时`;
    return subject ? `执行与「${subject}」直接相关的任务或核查时` : "";
}

export function kindGuide(kind) {
    return Object.hasOwn(GUIDANCE, kind) ? GUIDANCE[kind] :
        ["在相关任务中提供上下文。", "核对来源、适用范围和留存价值。"];
}

export function groupedProposals(items) {
    const groups = new Map();
    for (const item of items) {
        const kind = item.type || "unknown";
        if (!groups.has(kind)) groups.set(kind, []);
        groups.get(kind).push(item);
    }
    return groups;
}

export function nextProposal(items, current) {
    const index = items.findIndex(item => item.path === current);
    return (items[index + 1] ?? items[index - 1])?.path;
}

export function sameContent(summary, detail) {
    const compact = text => (text ?? "").replace(/\s+/gu, "");
    return Boolean(compact(summary)) && compact(summary) === compact(detail);
}

export function queuePreview(item) {
    return plainSummary(item.review_summary || item.summary) || "暂无摘要";
}

function fold(el, label, ...nodes) {
    const panel = el("details", "", "review-fold");
    panel.append(el("summary", label), ...nodes);
    return panel;
}

function display(map, key) {
    return Object.hasOwn(map, key) ? map[key] : key;
}

function reviewGuide(ui, kind) {
    const {el, labelFor} = ui;
    const box = el("div", "", "review-guide");
    const [purpose, check] = kindGuide(kind);
    box.append(el("strong", labelFor("type", kind) || "其他记忆"),
        el("p", purpose), el("p", "审批检查 · " + check, "muted"));
    return box;
}

function proof(ui, item, note, link) {
    const {el, labelFor} = ui;
    const review = note.review ?? {};
    const verification = review.verification ?? "legacy_unchecked";
    const box = el("section", "", "review-evidence");
    box.append(el("h3", "证据与来源"),
        el("p", "核验状态 · " + display(VERIFICATION, verification), "metadata"));
    const refs = new Map();
    for (const source of item.evidence ?? []) {
        refs.set(source.path || source.title, source);
    }
    for (const ref of review.source_refs ?? []) {
        if (!refs.has(ref)) refs.set(ref, {title: ref});
    }
    if (!refs.size) box.append(el("p", "缺少来源或证据引用。", "banner warn"));
    else {
        const list = el("ul");
        for (const source of refs.values()) {
            const row = el("li");
            const href = safeMarkupUrl(source.title);
            if (source.path && link) row.append(link(source));
            else if (href) {
                const anchor = el("a", source.title);
                anchor.href = href;
                anchor.target = "_blank";
                anchor.rel = "noopener noreferrer";
                row.append(anchor);
            } else row.append(el("span", source.title));
            list.append(row);
        }
        box.append(list);
    }
    if (["legacy_unchecked", "unverified", "inferred"].includes(verification)) {
        box.append(el("p", "请核对独立证据和实际验证结果。", "metadata"));
    }
    if (note.frontmatter?.last_validated_at) {
        box.append(el("p", "最近核验 · " + note.frontmatter.last_validated_at, "metadata"));
    }
    if (note.frontmatter?.verification && note.frontmatter.verification !== verification) {
        box.append(el("p", typeof note.frontmatter.verification === "string"
            ? note.frontmatter.verification : JSON.stringify(note.frontmatter.verification), "metadata"));
    }
    const flags = note.frontmatter?.risk_flags ?? item.risk_flags;
    if (Array.isArray(flags) && flags.length) {
        box.append(el("p", "扫描标记 · " + flags.map(flag => labelFor("risk", flag)).join("、"), "metadata"));
    }
    return box;
}

export function decisionCard(ui, item, note, {link, audit = true} = {}) {
    const {el, labelFor, markdown} = ui;
    const meta = note.frontmatter ?? item;
    const {summary, detail} = note.review ?? {summary: item.summary, detail: note.body};
    const card = el("article", "", "decision-card stack");
    const conclusion = plainSummary(summary) || plainSummary(detail);
    const lead = el("section", "", "review-lead");
    lead.append(el("h3", "一句话结论"), el("p", conclusion || note.title || item.title));
    const trigger = el("section", "", "review-trigger");
    trigger.append(el("h3", "召回触发条件"));
    if (meta.applies_when) trigger.append(markdown(meta.applies_when));
    else {
        trigger.append(el("p", "未设置触发条件，请核对适用边界。"));
        if (meta.applicability) trigger.append(el("p", "适用说明 · " + meta.applicability, "metadata"));
    }
    const scope = el("dl", "", "review-facts");
    for (const [key, label, value] of [
        ["scope", "作用域", meta.scope], ["project", "项目", meta.project], ["sensitivity", "敏感度", meta.sensitivity],
        ["path", "入库位置", item.approval_target ?? item.target_path],
    ]) {
        const pair = el("div");
        pair.append(el("dt", label), el("dd", labelFor(key, value) || (key === "path" ? "待核对" : "—")));
        scope.append(pair);
    }
    const rationale = el("p", [item.tier, ...(item.risk_reasons ?? []).map(reason => labelFor("risk", reason))]
        .filter(Boolean).join(" · "), item.tier === "L3" ? "banner warn" : "metadata");
    const core = el("section", "", "review-core stack");
    core.append(el("h3", "核心要点"));
    if (summary) core.append(markdown(summary));
    if (detail) {
        const title = display(DETAIL, meta.type) || "正文详情";
        if (sameContent(summary, detail)) core.append(fold(el, title + " · 与摘要内容一致", markdown(detail)));
        else core.append(el("h4", title), markdown(detail));
    }
    const evidence = proof(ui, item, note, link);
    card.append(lead, trigger, scope, rationale, reviewGuide(ui, meta.type ?? item.type), evidence, core);
    if (audit) {
        const record = {
            proposal_id: item.proposal_key ?? note.id,
            sha256: note.sha256,
            revision_sha256: meta.revision_sha256,
            content_hash: meta.content_hash,
            proposed_by: meta.proposed_by,
            created_at: meta.created_at,
            updated_at: meta.updated_at,
            change_plan: meta.change_plan,
        };
        card.append(fold(el, "审批元数据", el("pre", JSON.stringify(record, null, 2), "markdown")),
            fold(el, "完整 Markdown 原文", el("pre", note.markdown, "markdown")));
    }
    return card;
}

export function comparisonRefs(item, note, data) {
    const candidates = new Map();
    function add(entry, reason) {
        if (!entry.path || entry.path === item.path || entry.sensitivity === "secret") return;
        if (!candidates.has(entry.path)) candidates.set(entry.path, {...entry, reason});
    }
    for (const ref of note.review?.replacement_refs ?? []) {
        const matches = (data.active_memories ?? []).filter(row => row.layer !== "team" &&
            (row.path === ref || row.id === ref));
        if (matches.length === 1) add(matches[0], "替换目标");
        else if (ref.startsWith("wiki/")) add({path: ref, title: ref}, "替换目标");
        else candidates.set(ref, {title: ref, reason: "替换目标未解析"});
    }
    for (const peer of item.topic_peers ?? []) add(peer, "同主题冲突");
    for (const group of data.conflicts ?? []) {
        if (!group.items.some(entry => entry.path === item.path)) continue;
        for (const entry of group.items) {
            if (entry.status === "active") add(entry, "冲突或重复");
        }
    }
    for (const entry of item.similar ?? []) add(entry, "相似记忆");
    const pendingPaths = new Set((data.proposals ?? []).filter(entry => entry.sensitivity !== "secret")
        .map(entry => entry.path));
    for (const entry of item.similar_pending ?? []) {
        if (pendingPaths.has(entry.path)) add(entry, "相似待审候选");
    }
    return [...candidates.values()];
}

export function compareMemory(ui, item, note, peer, openPending) {
    const {el, markdown} = ui;
    const content = entry => {
        const {summary, detail} = entry.review ?? {detail: entry.body};
        return [summary, sameContent(summary, detail) ? "" : detail].filter(Boolean).join("\n\n");
    };
    const text = entry => [
        "标题 · " + entry.title,
        "触发条件 · " + (entry.frontmatter?.applies_when || "未设置"),
        "", content(entry),
    ].join("\n");
    const pair = el("div", "", "review-comparison");
    for (const [label, entry] of [[openPending ? "另一条待审候选" : "现有记忆", peer], ["本次候选", note]]) {
        const column = el("section", "", "stack");
        column.append(el("h4", label), el("strong", entry.title),
            el("p", "触发条件 · " + (entry.frontmatter?.applies_when || "未设置"), "metadata"),
            markdown(content(entry)));
        pair.append(column);
    }
    return fold(el, item.reason + " · " + peer.title,
        ...(openPending ? [ui.button("打开此待审项", openPending)] : []), pair,
        fold(el, "行级差异", diffView(ui, text(peer), text(note))));
}

export function proposalEditor(ui, item, note, types, actions, callbacks, options = {}) {
    const {el, input, select, textarea, field, button, labelFor, api, ask, renderError} = ui;
    const {saved, approved, cancel, reload} = callbacks;
    const panel = el("div", "", "proposal-editor stack");
    const meta = note.frontmatter;
    const review = note.review;
    const kinds = [...new Set([meta.type, ...types].filter(Boolean))];
    const projectInput = input("text", meta.project || "");
    projectInput.placeholder = "留空表示全局生效（建议填标准项目名，勿填绝对路径）";
    const projects = [...new Set((options.projects || []).filter(Boolean))];
    if (projects.length) {
        const listId = "proposal-project-options";
        projectInput.setAttribute("list", listId);
        const datalist = el("datalist");
        datalist.id = listId;
        for (const name of projects) {
            const opt = el("option");
            opt.value = name;
            datalist.append(opt);
        }
        panel.append(datalist);
    }
    const controls = {
        title: input("text", note.title),
        type: select(kinds.map(kind => [kind, labelFor("type", kind)]), meta.type || "knowledge_node"),
        project: projectInput,
        applies_when: textarea(meta.applies_when || "", 2),
        summary: textarea(review.summary, 4),
        detail: textarea(review.detail, 10),
    };
    const guide = el("div");
    const showGuide = () => guide.replaceChildren(reviewGuide(ui, controls.type.value));
    controls.type.addEventListener("change", showGuide);
    const fields = el("div", "", "stack");
    for (const [key, control] of Object.entries(controls)) {
        control.name = key;
        const wrap = field(EDIT_FIELDS[key], control);
        if (key === "applies_when") {
            const hint = button("从正文提炼适用条件草稿", () => {
                const draftText = suggestAppliesWhen(controls.title.value, controls.summary.value, controls.detail.value);
                if (draftText) controls.applies_when.value = draftText;
                controls.applies_when.focus();
            });
            wrap.append(hint);
        }
        fields.append(wrap);
    }
    const preview = el("div");
    preview.hidden = true;
    const errors = el("div");
    errors.setAttribute("role", "status");
    panel.append(guide, fields, preview, errors);
    showGuide();
    const request = (action, draft, extra) => api("/api/proposals/action", {
        action, id: item.proposal_key, revision: note.sha256, draft, ...extra,
    });
    const previewButton = button("预览", async () => {
        if (!preview.hidden) {
            fields.hidden = false;
            preview.hidden = true;
            previewButton.textContent = "预览";
            previewButton.setAttribute("aria-pressed", "false");
            return;
        }
        await run(async draft => {
            const result = await request("preview-edit", draft);
            preview.replaceChildren(decisionCard(ui, {...result, evidence: item.evidence}, result, {audit: false}));
            fields.hidden = true;
            preview.hidden = false;
            previewButton.textContent = "返回编辑";
            previewButton.setAttribute("aria-pressed", "true");
        });
    });
    previewButton.setAttribute("aria-pressed", "false");
    const save = button("保存修改（继续待审）", () => run(async draft => {
        await request("edit", draft);
        await saved();
    }));
    const approve = button("保存微调并批准入库", () => run(async draft => {
        const result = await request("preview-edit", draft);
        const changes = result.changed_fields.map(key => EDIT_FIELDS[key]).join("、");
        const confirmed = await ask("确认入库此微调版本", {
            description: changes ? "修改字段 · " + changes : "当前草稿的字段没有变化。",
            items: [result.title],
            content: decisionCard(ui, {...result, evidence: item.evidence}, result, {audit: false}),
            action: "批准并归档", danger: true,
        });
        if (!confirmed || !panel.isConnected) return;
        await request("edit-and-approve", draft, {confirmed: true, confirmation: result.confirmation});
        await approved();
    }), "primary");
    const close = button("取消", cancel);
    actions.replaceChildren(previewButton, save, approve, close);

    async function run(task) {
        const previousFocus = document.activeElement;
        const draft = Object.fromEntries(Object.entries(controls).map(([key, node]) => [key, node.value]));
        const buttons = [previewButton, save, approve, close];
        errors.replaceChildren();
        for (const node of buttons) node.disabled = true;
        for (const node of Object.values(controls)) node.disabled = true;
        try {
            await task(draft);
        } catch (error) {
            renderError(errors, error);
            if (error.status === 409) errors.append(button("刷新并查看磁盘版本", reload));
            errors.scrollIntoView({block: "nearest"});
        } finally {
            for (const node of buttons) node.disabled = false;
            for (const node of Object.values(controls)) node.disabled = false;
            if (panel.isConnected && document.activeElement === document.body) previousFocus?.focus();
        }
    }
    return {panel, focus: () => controls.title.focus()};
}
