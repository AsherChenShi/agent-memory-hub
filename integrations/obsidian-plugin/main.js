const { Plugin, ItemView, MarkdownView, Modal, Notice, setIcon } = require("obsidian");
const { execFile } = require("child_process");
const { accessSync, constants } = require("fs");
const path = require("path");

const VIEW_TYPE = "agent-memory-hub-console";
const VIEW_TYPE_INSPECTOR = "agent-memory-hub-inspector";
const VIEW_TITLE = "Agent Memory Hub 治理台";
const DASHBOARD = "obsidian/Dashboard.md";
const LINEAGE_CANVAS = "obsidian/Lineage.canvas";
const REVIEW_INBOX = "obsidian/Review-Inbox.base";
const SENSITIVITIES = ["local-private", "project-public", "public"];
const TARGET_DIRECTORIES = {
    decision: "wiki/decisions", knowledge_node: "wiki/nodes", procedural: "wiki/runbooks",
    preference: "wiki/preferences", profile: "wiki/profiles", pitfall: "wiki/pitfalls",
    project_rule: "wiki/project-rules",
};
const STUDIO_FIELDS = [
    ["title", "标题"],
    ["type", "类型", Object.keys(TARGET_DIRECTORIES)],
    ["scope", "作用域", ["global", "project"]],
    ["project", "项目"],
    ["sensitivity", "敏感级别", ["public", "project-public", "local-private", "confidential"]],
    ["topic_key", "主题键"],
    ["applies_when", "适用条件"],
    ["valid_from", "生效时间"],
    ["valid_until", "失效时间"],
];
const QUICK_PROMPTS = ["精炼为规则要点", "补充适用边界", "转为踩坑记录 Pitfall", "收敛敏感内容"];
const CONFLICT_MESSAGE = "底层文件已在外部更新，您的草稿已保留，可复制或重新加载最新文件后合并";
const LEVEL_COLORS = {
    public: "public",
    "project-public": "project",
    "local-private": "private",
    confidential: "confidential",
    secret: "secret",
};
const REVIEW_TIERS = {
    L3: { label: ["L3 · 高风险", "L3 · High risk"], tone: "deny" },
    L2: { label: ["L2 · 常规", "L2 · Standard"], tone: "reference" },
    L1: { label: ["L1 · 快速复核", "L1 · Quick review"], tone: "allow" },
};
const ACCESS = {
    allow: { badge: "全文可见", filter: "全文可见" },
    reference: { badge: "引用级保护", filter: "仅引用保护" },
    deny: { badge: "已拦截隐身", filter: "物理拦截" },
};
const TABS = [
    ["overview", "总览", "Overview", "layout-dashboard"],
    ["review", "待审审批台", "Review desk", "inbox"],
    ["health", "健康与维护", "Health & Maintenance", "activity"],
    ["debugger", "召回调试台", "Recall debugger", "terminal"],
    ["conflicts", "冲突裁决台", "Conflicts", "git-compare"],
    ["exposure", "Agent 暴露面模拟器", "Agent access", "shield"],
    ["active", "正式记忆巡检", "Canonical memory inspection", "database"],
    ["timeline", "演化时间线", "Timeline", "history"],
    ["lineage", "记忆血缘与演进", "Memory lineage", "network"],
];
const TIMELINE_LABELS = {
    created: "创建", approved: "批准", recalled: "撤回", updated: "更新", superseded: "被替代", feedback: "反馈",
};
const FILTERED_LABELS = {
    denied_count: "权限拦截", redacted_count: "引用脱敏", anchor_demoted_count: "锚点降权",
    feedback_demoted_count: "反馈降权", budget_omitted_count: "超出预算",
    suppressed_low_utility_count: "自动移出默认上下文",
};
const FEEDBACK = [
    ["helpful", "👍 有用", "已记录有用反馈"],
    ["misleading", "👎 误导", "已记录误导反馈"],
];
const REVIEW_ACTIONS = {
    approve: { title: ["批准提案入库", "Approve proposal"], confirm: ["确认批准", "Confirm approval"] },
    reject: { title: ["驳回提案", "Reject proposal"], confirm: ["确认驳回", "Confirm rejection"], reason: ["驳回原因", "Reason for rejection"] },
    recall: { title: ["撤回超期记忆", "Recall outdated memory"], confirm: ["确认撤回", "Confirm recall"], reason: ["撤回原因", "Reason for recall"] },
};
const STALE_GROUPS = [
    ["decay", "超期的事实与推断记忆", "Overdue factual and inferred notes"],
    ["protected", "排序保护的规则与偏好", "Rank-protected rules and preferences"],
    ["other", "其他超期笔记", "Other overdue notes"],
];
const MAX_REASON_LENGTH = 2000;

function localizer(locale) {
    return (zh, en) => locale === "en" ? en : zh;
}

function inboxBrief(data, locale) {
    const { proposals, captures, action_summary: { pending_by_tier: tiers } } = data;
    const t = localizer(locale);
    const kinds = [
        tiers.L3 && t("需重点把关的高风险提案", "high-risk proposals requiring careful review"),
        tiers.L2 && t("需逐条核对的常规提案", "regular proposals for individual review"),
        tiers.L1 && t("可快速复核的个人偏好提案", "personal preference proposals eligible for quick review"),
        captures.length && t("待核对来源与价值的采集条目", "captures awaiting a source and relevance check"),
    ].filter(Boolean);
    const queue = proposals.length || !captures.length ? "proposals" : "captures";
    if (!kinds.length) return { queue, headline: t("收件箱暂无待审项", "Inbox is clear"),
        detail: t("当前没有待审提案或采集。", "There are no proposals or captures awaiting review.") };
    const headline = tiers.L3 ? t(`审查高风险提案 · ${tiers.L3} 条`, `Review high-risk proposals · ${tiers.L3}`)
        : proposals.length ? t("有提案等待审批", "Proposals await review") : t("采集收件箱待分拣", "Captures await triage");
    const list = new Intl.ListFormat(locale).format(kinds);
    return { queue, headline, highRisk: Boolean(tiers.L3), detail: t(`当前有${list}。进入审批台核对内容和依据。`,
        `The inbox contains ${list}. Open the review desk to check the content and its evidence.`) };
}

function validId(value) {
    return typeof value === "string" && value.length <= 128
        && /^[A-Za-z0-9]/.test(value) && !/[^A-Za-z0-9_.-]/.test(value);
}

function canonicalPath(value) {
    return typeof value === "string" && /^(wiki|profile|agents|projects)\/.+\.md$/i.test(value)
        && !/[\\\p{Cc}]/u.test(value) && value.split("/").every(part => part && part !== "." && part !== "..");
}

function feedbackAllowed(item) {
    return canonicalPath(item.path) && (validId(item.id) || item.id === item.path);
}

function proposalKeyAllowed(item) {
    return validId(item.proposal_key) && item.path === `inbox/proposals/${item.proposal_key}.md`;
}

function packNotePath(path) {
    return typeof path === "string" && /^[A-Za-z0-9_]/.test(path) && /\.(md|ya?ml)$/i.test(path)
        && !/[\\\p{Cc}]/u.test(path) && path.split("/").every(part => part && part !== "." && part !== "..");
}

function cliError(error, stdout, stderr) {
    try {
        const result = JSON.parse(stdout);
        if (result.error) return result.message || result.error;
    } catch {
        // The CLI can also report errors on stderr.
    }
    return stderr.trim().split("\n").pop() || error.message;
}

function runCli(basePath, args, stdinText) {
    let python = "python3";
    try {
        accessSync("/usr/bin/python3", constants.X_OK);
        python = "/usr/bin/python3";
    } catch {
        // Fall back to the augmented PATH on other desktop installations.
    }
    return new Promise((resolve, reject) => {
        const child = execFile(python, [path.join(basePath, "bin", "agent-memory-cli"), ...args], {
            cwd: basePath,
            encoding: "utf8",
            maxBuffer: 32 * 1024 * 1024,
            env: {
                ...process.env,
                PATH: "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + (process.env.PATH || ""),
                LANG: "en_US.UTF-8",
                LC_ALL: "en_US.UTF-8",
            },
        }, (error, stdout, stderr) => {
            if (error) {
                reject(new Error(cliError(error, stdout, stderr)));
                return;
            }
            try {
                const result = JSON.parse(stdout);
                if (result?.error) reject(new Error(result.message || result.error));
                else resolve(result);
            } catch {
                reject(new Error("CLI 未返回有效的 JSON。"));
            }
        });
        if (stdinText !== undefined) {
            // The CLI may exit before reading stdin. Its callback supplies the exit error.
            child.stdin.on("error", error => {
                if (error.code !== "EPIPE") reject(error);
            });
            child.stdin.end(stdinText, "utf8");
        }
    });
}

function studioArgs(action, id, ...flags) {
    return id.startsWith("-")
        ? ["proposals", action, ...flags, "--", id]
        : ["proposals", action, id, ...flags];
}

function draftChanged(before, after) {
    return before.body !== after.body || STUDIO_FIELDS.some(([key]) => before[key] !== after[key]);
}

function bodyDiff(before, after) {
    const lines = [];
    const oldLines = before ? before.split("\n") : [];
    const newLines = after ? after.split("\n") : [];
    let start = 0;
    let oldEnd = oldLines.length;
    let newEnd = newLines.length;
    while (start < oldEnd && start < newEnd && oldLines[start] === newLines[start]) {
        lines.push(["ctx", oldLines[start++]]);
    }
    while (oldEnd > start && newEnd > start && oldLines[oldEnd - 1] === newLines[newEnd - 1]) {
        oldEnd--;
        newEnd--;
    }
    const width = newEnd - start + 1;
    const cells = (oldEnd - start + 1) * width;
    if (cells <= 250000) {
        const lengths = new Uint16Array(cells);
        const index = (i, j) => (i - start) * width + j - start;
        for (let i = oldEnd - 1; i >= start; i--) {
            for (let j = newEnd - 1; j >= start; j--) {
                lengths[index(i, j)] = oldLines[i] === newLines[j] ? 1 + lengths[index(i + 1, j + 1)]
                    : Math.max(lengths[index(i + 1, j)], lengths[index(i, j + 1)]);
            }
        }
        let i = start;
        let j = start;
        while (i < oldEnd || j < newEnd) {
            if (i < oldEnd && j < newEnd && oldLines[i] === newLines[j]) {
                lines.push(["ctx", oldLines[i++]]);
                j++;
            } else if (i < oldEnd && (j === newEnd || lengths[index(i + 1, j)] >= lengths[index(i, j + 1)])) {
                lines.push(["del", oldLines[i++]]);
            } else {
                lines.push(["add", newLines[j++]]);
            }
        }
    } else {
        for (let i = start; i < oldEnd; i++) lines.push(["del", oldLines[i]]);
        for (let j = start; j < newEnd; j++) lines.push(["add", newLines[j]]);
    }
    for (let i = oldEnd; i < oldLines.length; i++) lines.push(["ctx", oldLines[i]]);
    return lines;
}

function diffLine(parent, kind, text) {
    const line = parent.createDiv({ cls: "amh-diff-line", text: { add: "+ ", del: "- ", ctx: "  " }[kind] + text });
    line.dataset.diff = kind;
}

function button(parent, label, callback, css = "amh-button") {
    const el = parent.createEl("button", { text: label, cls: css, attr: { type: "button" } });
    el.addEventListener("click", callback);
    return el;
}

function selectButton(parent, label, selected, callback, css = "amh-pill") {
    const el = button(parent, label, callback, css);
    el.setAttribute("aria-pressed", String(selected));
    return el;
}

function badge(parent, label, tone = "") {
    const el = parent.createEl("span", { text: label, cls: "amh-badge" });
    if (tone) el.dataset.tone = tone;
    return el;
}

function empty(parent, message) {
    parent.createDiv({ cls: "amh-empty", text: message });
}

function noteFilters() {
    return { search: "", project: "", topic: "", sensitivity: "", hygiene: "", tier: "", verification: "", age: "" };
}

function reviewQueueState() {
    return { filters: noteFilters(), selectedId: "", listScroll: 0, pageScroll: 0 };
}

function svgNode(parent, tag, attrs) {
    const node = parent.ownerDocument.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
    parent.appendChild(node);
    return node;
}

function ratio(value, total) {
    return total > 0 ? Math.max(0, Math.min(100, 100 * value / total)) : null;
}

function distribution(items, key) {
    const counts = new Map();
    for (const item of items) {
        const label = item[key] || "";
        counts.set(label, (counts.get(label) || 0) + 1);
    }
    return [...counts].sort(([a, first], [b, second]) => second - first || a.localeCompare(b));
}

function memoryAge(days) {
    if (!Number.isInteger(days) || days < 0) return "unknown";
    if (days <= 7) return "week";
    if (days <= 30) return "month";
    return days <= 90 ? "quarter" : "older";
}

function ageChoices(t) {
    return [
        ["week", t("7 天内", "≤7 days"), "allow"], ["month", t("8–30 天", "8–30 days"), "project"],
        ["quarter", t("31–90 天", "31–90 days"), "capture"], ["older", t("90 天以上", ">90 days"), "reference"],
        ["unknown", t("日期未知", "Unknown"), "private"],
    ];
}

function verificationChoices(t) {
    return [
        ["verified", t("已验证", "Verified"), "allow"],
        ["inferred", t("推断", "Inferred"), "capture"],
        ["unverified", t("待核验", "Unverified"), "project"],
    ];
}

function lineageAdjacency(edges) {
    const graph = { up: new Map(), down: new Map(), both: new Map() };
    const link = (map, from, to) => {
        if (!map.has(from)) map.set(from, []);
        map.get(from).push(to);
    };
    for (const { from, to } of edges) {
        link(graph.up, to, from);
        link(graph.down, from, to);
        link(graph.both, from, to);
        link(graph.both, to, from);
    }
    return graph;
}

function lineageDistances(adjacent, focus, limit) {
    const distances = new Map([[focus, 0]]);
    // Map iteration also visits newly appended nodes in breadth-first order.
    for (const [key, depth] of distances) {
        if (depth >= limit) continue;
        for (const next of adjacent.get(key) || []) {
            if (!distances.has(next)) distances.set(next, depth + 1);
        }
    }
    return distances;
}

function lineageLayer(node, t) {
    return ({
        source: [t("原始来源", "Source"), "project"],
        capture: [t("采集切片", "Capture"), "capture"],
        proposal: [node.path ? t("治理提案", "Proposal") : t("已批提案快照", "Approved proposal snapshot"), "reference"],
        memory: [t("正式记忆", "Canonical memory"), "allow"],
    })[node.layer];
}

function panelSection(parent, label, extraClass = "") {
    const section = parent.createEl("section", { cls: `amh-instrument ${extraClass}`.trim() });
    section.createEl("h2", { text: label });
    return section;
}

function meter(parent, segments, label) {
    const bar = parent.createDiv({
        cls: "amh-segments",
        attr: { role: "img", "aria-label": label },
    });
    for (const [width, tone] of segments) {
        if (!width) continue;
        const fill = bar.createEl("span");
        fill.dataset.tone = tone;
        fill.setAttribute("style", `width: ${width}%`);
    }
    return bar;
}

class ReviewModal extends Modal {
    constructor(app, item, action, submit, locale, origin) {
        super(app);
        this.item = item;
        this.action = action;
        this.submit = submit;
        this.t = localizer(locale);
        this.origin = origin;
        this.confirmed = false;
    }

    onOpen() {
        const { contentEl, item } = this;
        const action = REVIEW_ACTIONS[this.action];
        const t = this.t;
        this.setTitle(t(...action.title));
        contentEl.addClass("amh-review-modal");
        contentEl.createEl("p", { cls: "amh-modal-title", text: item.title });
        contentEl.createEl("code", { text: item.id });

        let reason;
        if (!action.reason) {
            const tier = REVIEW_TIERS[item.tier];
            if (tier) badge(contentEl, t(...tier.label), tier.tone);
            const destination = contentEl.createDiv({ cls: "amh-review-destination" });
            destination.createEl("strong", { text: t("批准后写入", "Write after approval") });
            destination.createEl("code", { text: item.approval_target });
        } else {
            const label = contentEl.createEl("label", { text: t(...action.reason) });
            reason = label.createEl("textarea", { attr: { rows: "3", required: "", maxlength: String(MAX_REASON_LENGTH) } });
            reason.addEventListener("input", () => reason.setCustomValidity(""));
        }

        const actions = contentEl.createDiv({ cls: "amh-actions" });
        button(actions, t("取消", "Cancel"), () => this.close());
        const confirm = button(actions, t(...action.confirm), () => {
            const value = reason?.value.trim();
            if (reason && (!value || value.length > MAX_REASON_LENGTH || /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/.test(value))) {
                reason.setCustomValidity(t(`请输入${action.reason[0]}（最多 ${MAX_REASON_LENGTH} 字，不含控制字符）。`,
                    `Enter a reason of up to ${MAX_REASON_LENGTH} characters without control characters.`));
                reason.reportValidity();
                reason.focus();
                return;
            }
            confirm.disabled = true;
            this.confirmed = true;
            this.close();
            void this.submit(value);
        }, "amh-button mod-cta");
        // Giving focus to Cancel keeps opening the approval dialog separate
        // from confirming it with a second explicit action.
        (reason || actions.firstElementChild).focus();
    }

    onClose() {
        this.contentEl.empty();
        if (!this.confirmed && this.origin) {
            void Promise.resolve().then(() => {
                if (this.origin.isConnected) this.origin.focus({ preventScroll: true });
            });
        }
    }
}

class BatchApprovalModal extends Modal {
    constructor(app, items, submit) {
        super(app);
        this.items = items;
        this.submit = submit;
    }

    onOpen() {
        this.setTitle("批量批准 L1");
        const { contentEl } = this;
        contentEl.addClass("amh-review-modal");
        contentEl.createEl("p", { text: `确认时将处理整个待审队列中符合 L1 条件的提案。当前预览 ${this.items.length} 条 L1，包含筛选隐藏的条目。` });
        const list = contentEl.createEl("ul", { cls: "amh-batch-ids" });
        for (const item of this.items) {
            const row = list.createEl("li");
            row.createEl("strong", { text: item.title });
            row.createEl("code", { text: item.id });
        }
        const actions = contentEl.createDiv({ cls: "amh-actions" });
        button(actions, "取消", () => this.close()).focus();
        const confirm = button(actions, "确认批量批准", () => {
            confirm.disabled = true;
            this.close();
            void this.submit();
        }, "amh-button mod-cta");
    }

    onClose() {
        this.contentEl.empty();
    }
}

class ConflictModal extends Modal {
    constructor(app, group, keep, submit) {
        super(app);
        this.group = group;
        this.keep = keep;
        this.submit = submit;
    }

    onOpen() {
        const { contentEl, group, keep } = this;
        this.setTitle(keep ? "确认保留记忆" : "编辑合并提案");
        contentEl.addClass("amh-review-modal");
        contentEl.createEl("p", { text: `${group.topic_key} · ${group.project || "全局"} · ${group.scope}` });
        contentEl.createEl("p", { text: keep
            ? `保留 ${keep.title}，其余同级条目将列入待审替代计划。`
            : "下列同级条目将列入待审合并计划。" });
        const list = contentEl.createEl("ul");
        for (const item of group.items) list.createEl("li", { text: `${item.title} · ${item.id}` });
        let title;
        let body;
        if (!keep) {
            title = contentEl.createEl("label", { text: "合并标题" }).createEl("input", {
                attr: { type: "text", required: "" },
            });
            body = contentEl.createEl("label", { text: "合并正文" }).createEl("textarea", {
                attr: { rows: "8", required: "" },
            });
            for (const field of [title, body]) {
                field.addEventListener("input", () => field.setCustomValidity(""));
            }
        }
        const actions = contentEl.createDiv({ cls: "amh-actions" });
        button(actions, "取消", () => this.close()).focus();
        const confirm = button(actions, "生成待审提案", () => {
            const missing = [title, body].find(field => field && !field.value.trim());
            if (missing) {
                missing.setCustomValidity("请填写合并标题和正文。");
                missing.reportValidity();
                missing.focus();
                return;
            }
            confirm.disabled = true;
            this.close();
            void this.submit(keep ? ["--keep", keep.id] : [
                `--merge-title=${title.value.trim()}`, `--merge-body=${body.value.trim()}`,
            ]);
        }, "amh-button mod-cta");
    }

    onClose() { this.contentEl.empty(); }
}

class CoauthorStudio {
    constructor(view, item, key) {
        this.view = view;
        this.item = item;
        this.key = key;
        this.request = 0;
        this.review = null;
        this.loading = false;
        this.busy = false;
        this.conflict = false;
        this.error = "";
        this.instruction = "";
        this.history = [];
        this.hasSavedHistory = false;
        this.showDiff = false;
    }

    get dirty() { return this.draft && draftChanged(this.saved, this.draft); }

    get editable() {
        return this.review?.editable === true && Boolean(this.draft);
    }

    get locked() { return this.loading || this.busy || this.view.busy; }

    mount(parent) {
        this.root = parent.createDiv({ cls: "amh-studio" });
        this.render();
    }

    unmount() { this.root = null; }

    async load(keepDraft = false) {
        const request = ++this.request;
        this.loading = true;
        this.error = "";
        this.view.render();
        try {
            const arg = this.key.startsWith("-") ? ["--json", "--", this.key] : [this.key, "--json"];
            const result = await this.view.plugin.cli("obsidian", "review-item", ...arg);
            if (this.view.closed || request !== this.request) return;
            if (!result.found && !result.readonly_reason) throw new Error("未找到可审阅条目。");
            const previous = this.draft;
            this.review = result;
            this.saved = result.draft ? { ...result.draft } : null;
            this.initial = previous && keepDraft ? this.initial : this.saved;
            this.draft = keepDraft && previous ? previous : this.saved && { ...this.saved };
            // A removed or newly restricted item still leaves the local draft available to copy.
            if (!this.saved && this.draft) this.saved = this.draft;
            this.history = result.chat_history || [];
            this.hasSavedHistory = this.history.length > 0;
            this.conflict = false;
            if (keepDraft && this.dirty) this.showDiff = true;
        } catch (error) {
            if (request === this.request) this.error = error.message;
        } finally {
            if (request === this.request) {
                this.loading = false;
                if (this.root && !this.view.closed) this.view.render();
            }
        }
    }

    target() {
        const { draft, review } = this;
        if (review.kind !== "proposal" || !review.target_path || !draft) return review.target_path;
        if (review.operation === "keep" || draft.type === this.saved.type) return review.target_path;
        const directory = Object.hasOwn(TARGET_DIRECTORIES, draft.type) && TARGET_DIRECTORIES[draft.type];
        return directory ? directory + "/" + review.target_path.split("/").pop() : review.target_path;
    }

    fail(error) {
        this.conflict = error.message.includes("REVISION_CONFLICT");
        this.error = this.conflict ? "" : error.message;
    }

    render() {
        const root = this.root;
        if (!root) return;
        root.empty();
        if (this.loading) {
            root.createDiv({ text: "正在读取定稿工作台…", attr: { role: "status" } });
            return;
        }
        if (this.conflict) {
            const alert = root.createDiv({ cls: "amh-error", text: CONFLICT_MESSAGE, attr: { role: "alert" } });
            button(alert, "重新加载最新文件", () => this.load(true)).disabled = this.locked;
        }
        if (this.error) root.createDiv({ cls: "amh-error", text: this.error, attr: { role: "alert" } });
        if (!this.review) {
            button(root, "重新加载最新文件", () => this.load()).disabled = this.locked;
            return;
        }
        if (!this.editable) {
            root.createDiv({ cls: "amh-readonly", text: this.review.readonly_reason || "此条目仅供查阅。", attr: { role: "status" } });
        }
        const provenance = this.review.provenance || {};
        const evidence = new Set([provenance.source_path, ...(provenance.evidence_refs || [])]
            .filter(ref => typeof ref === "string" && ref.endsWith(".md")));
        if (provenance.source_trust || evidence.size) {
            const links = root.createDiv({ cls: "amh-pills amh-studio-evidence" });
            if (provenance.source_trust) badge(links, provenance.source_trust);
            for (const ref of evidence) button(links, "证据 · " + ref, () => this.view.openNote(ref), "amh-pill");
        }
        if (!this.draft) return;
        const top = root.createDiv({ cls: "amh-actions amh-studio-top" });
        const dirty = top.createEl("span", { cls: "amh-dirty", attr: { role: "status" } });
        const destination = badge(top, "", "project");
        const reset = button(top, "↺ 还原初始稿", () => {
            this.draft = { ...this.initial };
            this.render();
        });
        selectButton(top, "🔍 查看改动对比", this.showDiff, () => {
            this.showDiff = !this.showDiff;
            this.render();
        });
        const columns = root.createDiv({ cls: "amh-studio-columns" });
        const editor = columns.createDiv({ cls: "amh-studio-editor" });
        editor.createEl("h4", { text: "定稿编辑器" });
        const fields = editor.createDiv({ cls: "amh-studio-fields" });
        const readonly = !this.editable || this.locked;
        const changed = () => {
            dirty.setText(this.dirty ? "已修改（未保存）" : "无未保存修改");
            const target = this.target();
            destination.hidden = this.review.kind !== "proposal" || !target;
            destination.setText(target ? "→ " + target : "");
            reset.disabled = readonly || !draftChanged(this.initial, this.draft);
            if (save) save.disabled = readonly || this.conflict || !this.dirty;
            if (approve) approve.disabled = readonly || this.conflict || !target;
            if (this.showDiff) this.renderDiff(diff);
        };
        for (const [key, label, choices] of STUDIO_FIELDS) {
            const field = fields.createEl("label", { text: label });
            const control = field.createEl(choices ? "select" : "input", {
                attr: { "aria-label": label, ...(choices ? {} : { type: "text" }) },
            });
            const value = this.draft[key] || "";
            if (choices) {
                for (const option of new Set([...choices, value])) control.createEl("option", { value: option, text: option });
                control.disabled = readonly;
            } else {
                control.readOnly = readonly;
            }
            control.value = value;
            control.addEventListener(choices ? "change" : "input", () => {
                if (readonly) return;
                this.draft[key] = control.value;
                changed();
            });
        }
        const body = editor.createEl("label", { text: "正文 Markdown" }).createEl("textarea", {
            cls: "amh-studio-body",
            attr: { "aria-label": "正文 Markdown", rows: "12", maxlength: "32000", spellcheck: "false" },
        });
        body.value = this.draft.body;
        body.readOnly = readonly;
        body.addEventListener("input", () => {
            if (readonly) return;
            this.draft.body = body.value;
            changed();
        });
        this.renderChat(columns.createDiv({ cls: "amh-studio-chat" }), readonly);
        const diff = root.createDiv({ cls: "amh-diff" });
        diff.hidden = !this.showDiff;
        const actions = root.createDiv({ cls: "amh-actions amh-studio-actions" });
        let save;
        let approve;
        if (this.editable) {
            if (this.review.kind === "proposal") {
                save = button(actions, "💾 保存待审稿", () => this.commit("update"));
                approve = button(actions, "✅ 保存并批准入库", () => this.confirmApproval(), "amh-button mod-cta");
            } else {
                const capture = this.review.kind === "capture";
                button(actions, capture ? "📥 定稿并生成待审提案" : "📝 生成替代提案",
                    () => this.commit(capture ? "promote-capture" : "supersede"), "amh-button mod-cta")
                    .disabled = readonly || this.conflict;
            }
        }
        changed();
    }

    renderChat(parent, readonly) {
        parent.createEl("h4", { text: "💬 与 AI 对话改写" });
        const thread = parent.createDiv({ cls: "amh-chat-thread", attr: { "aria-label": "改写对话" } });
        for (const turn of this.history) {
            const entry = thread.createDiv({ cls: "amh-chat-turn" });
            entry.dataset.role = turn.role;
            entry.createEl("strong", { text: turn.role === "user" ? "你" : "AI" });
            entry.createEl("p", { text: turn.content });
            const labels = entry.createDiv({ cls: "amh-pills" });
            if (turn.backend_used) badge(labels, turn.backend_used, "project");
            for (const field of turn.changed_fields || turn.applied_Summary?.split(", ").filter(Boolean) || []) {
                badge(labels, field);
            }
            if (turn.before) {
                button(labels, "↩ 撤回此轮改写", () => {
                    this.draft = { ...turn.before };
                    this.history = this.history.slice(0, this.history.indexOf(turn) - 1);
                    this.showDiff = true;
                    this.render();
                }).disabled = readonly;
            }
        }
        thread.scrollTop = thread.scrollHeight;
        if (!this.editable) return;
        const disabled = readonly || this.conflict;
        const prompts = parent.createDiv({ cls: "amh-pills amh-chat-prompts" });
        const input = parent.createEl("textarea", { attr: { "aria-label": "AI 改写指令", rows: "3", maxlength: "4000" } });
        input.value = this.instruction;
        input.disabled = disabled;
        for (const prompt of QUICK_PROMPTS) {
            button(prompts, prompt, () => {
                this.instruction = input.value = prompt;
                send.disabled = false;
                input.focus();
            }, "amh-pill").disabled = disabled;
        }
        const actions = parent.createDiv({ cls: "amh-actions" });
        const send = button(actions, "✨ 发送给 AI 改写", () => this.chat(false), "amh-button mod-cta");
        send.disabled = disabled || !this.instruction.trim();
        input.addEventListener("input", () => {
            this.instruction = input.value;
            send.disabled = disabled || !input.value.trim();
        });
        input.addEventListener("keydown", event => {
            if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && !event.isComposing) {
                event.preventDefault();
                void this.chat(false);
            }
        });
        button(actions, "清空对话", () => this.chat(true)).disabled = disabled || !this.hasSavedHistory;
        if (this.busy) parent.createDiv({ cls: "amh-muted", text: "正在处理对话…", attr: { role: "status" } });
    }

    renderDiff(parent) {
        parent.empty();
        parent.createEl("h4", { text: "与磁盘版本对比" });
        if (!this.dirty) {
            empty(parent, "当前草稿与磁盘版本一致。");
            return;
        }
        for (const [key, label] of STUDIO_FIELDS) {
            if (this.saved[key] === this.draft[key]) continue;
            diffLine(parent, "del", label + " · " + (this.saved[key] || "—"));
            diffLine(parent, "add", label + " · " + (this.draft[key] || "—"));
        }
        if (this.saved.body !== this.draft.body) {
            for (const [kind, line] of bodyDiff(this.saved.body, this.draft.body)) diffLine(parent, kind, line);
        }
    }

    async chat(reset) {
        const instruction = this.instruction.trim();
        if (this.locked || this.conflict || !this.editable || (!reset && !instruction)) return;
        this.busy = true;
        this.error = "";
        this.render();
        try {
            const { id, revision } = this.review;
            if (reset) {
                await this.view.plugin.cli(...studioArgs("refine", id, "--reset-history", "--json"));
                this.history = [];
                this.hasSavedHistory = false;
                this.instruction = "";
            } else {
                const history = this.history.slice(-12).map(({ role, content }) => ({ role, content }));
                const result = await this.inputCommand("refine", { instruction, draft: this.draft, history });
                this.hasSavedHistory = true;
                if (result.revision !== revision) throw new Error("REVISION_CONFLICT");
                this.history = [...this.history, { role: "user", content: instruction }, {
                    role: "assistant", content: result.assistant_reply, backend_used: result.backend_used,
                    changed_fields: result.changed_fields, before: { ...this.draft },
                }].slice(-20);
                this.draft = { ...result.draft };
                this.instruction = "";
                this.showDiff = true;
            }
        } catch (error) {
            this.fail(error);
        } finally {
            this.busy = false;
            this.render();
        }
    }

    inputCommand(action, payload, ...flags) {
        const args = studioArgs(action, this.review.id, ...flags, "--input", "-", "--json");
        return this.view.plugin.cliWithInput(args, JSON.stringify(payload));
    }

    confirmApproval() {
        const target = this.target();
        if (this.locked || this.conflict || !this.editable || !target) return;
        const draft = { ...this.draft };
        const revision = this.review.revision;
        const title = draft.title.trim();
        if (!title || !draft.body.trim()) {
            this.fail(new Error("标题和正文不能为空。"));
            this.render();
            return;
        }
        new ReviewModal(this.view.app, { id: this.review.id, title, approval_target: target }, "approve", () => {
            if (this.review.revision !== revision || draftChanged(draft, this.draft)) {
                this.fail(new Error("草稿已更新，请重新确认批准。"));
                this.render();
                return;
            }
            return this.commit("approve", { target, title });
        }, this.view.plugin.uiLocale).open();
    }

    async commit(action, confirmation) {
        if (this.locked || this.conflict || !this.editable) return;
        const { view } = this;
        view.busy = true;
        view.error = "";
        this.error = "";
        view.render();
        let message;
        let changedDisk = false;
        try {
            const approving = action === "approve";
            if (!approving || this.dirty) {
                const result = await this.inputCommand(approving ? "update" : action, { draft: this.draft },
                    "--if-revision", this.review.revision);
                changedDisk = true;
                if (approving || action === "update") {
                    this.review = { ...this.review, revision: result.revision, target_path: result.target_path };
                    this.saved = { ...result.draft };
                    this.draft = { ...this.saved };
                    message = "已保存提案修改";
                    if (approving && (result.target_path !== confirmation.target || this.draft.title !== confirmation.title)) {
                        throw new Error("已保存，但最终标题或入库位置已变更，请重新确认批准。");
                    }
                } else {
                    view.finishStudio(this);
                    view.selectNewProposal(result.proposal_id);
                    message = (action === "supersede" ? "已生成替代提案 " : "已生成待审提案 ") + result.proposal_id;
                }
            }
            if (approving) {
                await view.plugin.cli(...studioArgs("approve", this.review.id,
                    "--by", "obsidian_ui", "--exact", "--if-revision", this.review.revision));
                changedDisk = true;
                view.finishStudio(this);
                message = "已按改写定稿批准入库";
            }
            if (message) new Notice(message);
        } catch (error) {
            this.fail(error);
        } finally {
            if (changedDisk) {
                try {
                    view.data = await view.plugin.loadGovernanceData();
                } catch (error) {
                    view.error = "刷新治理数据失败：" + error.message;
                }
            }
            view.busy = false;
            if (!view.closed) view.render();
        }
    }
}

class GovernanceView extends ItemView {
    constructor(leaf, plugin) {
        super(leaf);
        this.plugin = plugin;
        this.tab = "overview";
        this.queue = "proposals";
        this.reviewQueues = { proposals: reviewQueueState(), captures: reviewQueueState() };
        this.reviewDetailOpen = false;
        this.studios = new Map();
        this.openStudioKey = null;
        this.focusedStudioKey = null;
        this.activeFilters = noteFilters();
        this.agent = "codex";
        this.access = "";
        this.debugFields = { task: "", agent: "codex", project: "", cwd: "", budget: "6000", delegation: "" };
        this.debugResult = null;
        this.debugError = "";
        this.debugBusy = false;
        this.timelineProject = "";
        this.lineageFocus = "";
        this.lineageDepth = 3;
        this.distributionKey = "project";
        this.data = null;
        this.openHealthSections = new Map();
        this.renewalPreview = null;
        this.episodePreview = null;
        this.error = "";
        this.busy = false;
        this.refreshPending = false;
        this.closed = false;
    }

    getViewType() { return VIEW_TYPE; }
    getDisplayText() { return VIEW_TITLE; }
    getIcon() { return "shield"; }

    async onOpen() {
        this.closed = false;
        this.contentEl.addClass("amh-view", "amh-cockpit-view");
        this.root = this.contentEl.createDiv({ cls: "amh-console amh-cockpit" });
        void this.reload(false);
    }

    async onClose() {
        this.closed = true;
        for (const studio of this.studios.values()) studio.unmount();
        this.contentEl.empty();
    }

    async reload(sync, actionArgs, successMessage) {
        if (this.busy || this.closed) return;
        this.busy = true;
        this.error = "";
        this.render();
        let result;
        try {
            if (actionArgs) {
                result = await this.plugin.cli(...actionArgs);
                if (successMessage) new Notice(successMessage);
            }
            if (sync) {
                try {
                    await this.plugin.cli("obsidian", "sync");
                } catch (error) {
                    if (!actionArgs) throw error;
                    this.error = this.t("Markdown 同步失败　", "Markdown sync failed — ") + error.message;
                }
            }
            this.data = await this.plugin.loadGovernanceData();
        } catch (error) {
            this.error = error.message;
            new Notice(this.t("治理台　", "Governance console — ") + error.message);
        } finally {
            this.busy = false;
            if (!this.closed) {
                this.render();
                if (this.refreshPending) {
                    this.refreshPending = false;
                    void this.reload(false);
                }
            }
        }
        return result;
    }

    openNote(notePath) {
        this.plugin.openNote(notePath, this.leaf);
    }

    async copyText(text) {
        try {
            await this.root.ownerDocument.defaultView.navigator.clipboard.writeText(text);
            new Notice(this.t("已复制", "Copied"));
        } catch {
            new Notice(this.t("无法访问剪贴板", "Clipboard unavailable"));
        }
    }

    graphButton(parent, label) {
        button(parent, label, () => this.plugin.openGraph(this.leaf));
    }

    changeTab(tab, queue, hygiene, inspectReview = false) {
        this.tab = tab;
        this.focusedStudioKey = null;
        this.reviewDetailOpen = inspectReview;
        if (queue) this.queue = queue;
        if (hygiene !== undefined) this.activeFilters.hygiene = hygiene;
        this.render();
        this.contentEl.scrollTop = 0;
        const target = inspectReview ? this.reviewDetailHeading : this.pageHeading;
        target?.focus({ preventScroll: true });
    }

    openReviewInbox(inbox) {
        const state = this.reviewQueues[inbox.queue];
        state.filters = { ...noteFilters(), tier: inbox.highRisk ? "L3" : "" };
        state.listScroll = 0;
        this.changeTab("review", inbox.queue);
    }

    openReviewItem(queue, item) {
        const state = this.reviewQueues[queue];
        state.filters = noteFilters();
        state.selectedId = item.id;
        state.listScroll = 0;
        state.pageScroll = 0;
        this.changeTab("review", queue, undefined, true);
    }

    render() {
        const { root, data } = this;
        this.locale = this.plugin.uiLocale;
        const t = this.t = localizer(this.locale);
        this.visibleStudio?.unmount();
        this.visibleStudio = null;
        this.reviewDetailHeading = null;
        root.empty();
        this.renderConsoleHeader(root, data);
        if (data) this.renderModules(root);
        const emergency = data?.emergency;
        if (emergency?.mode && emergency.mode !== "normal") {
            const banner = root.createDiv({ cls: "amh-emergency", attr: { role: "alert" } });
            banner.dataset.tone = emergency.mode === "shutdown" ? "deny" : "reference";
            banner.createEl("strong", {
                text: emergency.mode === "shutdown" ? t("紧急停用 · shutdown", "Emergency shutdown")
                    : t("紧急限制 · restricted", "Emergency restrictions"),
            });
            if (emergency.reason) banner.createDiv({ text: emergency.reason });
        }
        if (this.error) root.createDiv({ cls: "amh-error", text: this.error, attr: { role: "alert" } });
        if (!data) return;

        const panel = root.createDiv({ cls: "amh-panel", attr: { "data-module": this.tab } });
        const module = TABS.find(([key]) => key === this.tab);
        this.pageHeading = panel.createEl("h1", { cls: "amh-module-heading", text: t(module[1], module[2]), attr: { tabindex: "-1" } });
        if (this.tab === "overview") this.renderOverview(panel);
        if (this.tab === "health") this.renderHealth(panel);
        if (this.tab === "review") this.renderReview(panel);
        if (this.tab === "debugger") this.renderDebugger(panel);
        if (this.tab === "conflicts") this.renderConflicts(panel);
        if (this.tab === "exposure") this.renderExposure(panel);
        if (this.tab === "active") this.renderActive(panel);
        if (this.tab === "timeline") this.renderTimeline(panel);
        if (this.tab === "lineage") this.renderLineage(panel);
    }

    renderConsoleHeader(root, data) {
        const t = this.t;
        const header = root.createEl("header", { cls: "amh-console-header" });
        const identity = header.createDiv({ cls: "amh-console-identity" });
        const emblem = identity.createDiv({ cls: "amh-console-emblem" });
        setIcon(emblem, "cpu");
        emblem.setAttribute("aria-hidden", "true");
        const title = identity.createDiv();
        title.createDiv({ cls: "amh-console-kicker", text: "COMMAND CONSOLE" });
        title.createDiv({ cls: "amh-console-brand", text: "Agent Memory Hub" });
        const commands = header.createDiv({ cls: "amh-console-commands" });
        const refresh = button(commands, t("刷新数据", "Refresh data"), () => this.reload(true), "amh-command amh-command-primary");
        refresh.disabled = this.busy;
        this.graphButton(commands, t("打开关系图谱", "Open graph"));
        button(commands, t("打开 Markdown 总览", "Open Markdown overview"), () => this.openNote(DASHBOARD));
        const statuses = header.createDiv({ cls: "amh-console-status", attr: { role: "status" } });
        const mode = data?.emergency?.mode;
        const system = this.busy ? [t("读取中", "Refreshing"), "project"]
            : this.error || !data ? [t("数据不可用", "Data unavailable"), "deny"]
            : mode === "shutdown" ? [t("紧急停用", "Emergency shutdown"), "deny"]
            : mode === "restricted" ? [t("访问受限", "Access restricted"), "reference"]
            : [t("索引在线", "Index ready"), "allow"];
        const health = statuses.createEl("span", { cls: "amh-console-led", text: system[0] });
        health.dataset.tone = system[1];
        if (data) {
            const stamp = (label, value) => {
                const date = new Date(value);
                if (!value || !Number.isFinite(date.valueOf())) return;
                const entry = statuses.createEl("span", { text: label + " " });
                entry.createEl("time", {
                    text: date.toLocaleString(this.locale, { dateStyle: "short", timeStyle: "medium" }),
                    attr: { datetime: value },
                });
            };
            stamp(t("快照", "Snapshot"), data.generated_at);
            stamp(t("视图更新", "Views updated"), data.telemetry?.dashboard_updated_at);
            if (!data.vault_status.views_synced) badge(statuses, t("视图待同步", "Views need sync"), "reference");
        }
        if (data?.overlay?.attached) {
            const { team_memory_count: count, team_firewall_blocked: blocked } = data.overlay;
            badge(statuses, t(`团队可见 ${count} · 拦截 ${blocked}`, `Team overlay · ${count} visible · ${blocked} blocked`), "project");
        }
    }

    renderModules(root) {
        const tabs = root.createEl("nav", { cls: "amh-tabs", attr: { "aria-label": this.t("治理台页面", "Governance pages") } });
        for (const [key, zh, en, icon] of TABS) {
            const control = button(tabs, this.t(zh, en), () => this.changeTab(key), "amh-tab");
            const glyph = control.createEl("span", { cls: "amh-module-icon", attr: { "aria-hidden": "true" } });
            setIcon(glyph, icon);
            if (key === this.tab) control.setAttribute("aria-current", "page");
        }
    }

    renderHealthCharts(parent, personal) {
        const t = this.t;
        const grid = parent.createDiv({ cls: "amh-health-charts" });
        const format = new Intl.NumberFormat(this.locale);
        const openNotes = filters => {
            this.activeFilters = { ...noteFilters(), ...filters };
            this.changeTab("active");
        };
        const noteCounts = new Map(distribution(personal, "verification"));
        const verification = panelSection(grid, t("记忆核验", "Memory verification"));
        const slices = verificationChoices(t).map(([key, label, tone]) => [key, label, tone,
            (noteCounts.get(key) || 0) + (key === "unverified" ? noteCounts.get("") || 0 : 0)]);
        const ring = verification.createDiv({ cls: "amh-health-ring" });
        const graphic = svgNode(ring, "svg", { viewBox: "0 0 112 112", role: "img",
            "aria-label": slices.map(([, label, , count]) => label + " " + count).join(" · ") });
        const circle = { cx: 56, cy: 56, r: 44, pathLength: 100, fill: "none", "stroke-width": 10 };
        svgNode(graphic, "circle", { ...circle, class: "amh-health-track" });
        let offset = 0;
        for (const [, , tone, count] of slices) {
            if (!count) continue;
            const share = ratio(count, personal.length);
            svgNode(graphic, "circle", { ...circle, "data-tone": tone, class: "amh-health-segment", transform: "rotate(-90 56 56)",
                "stroke-dasharray": share + " 100", "stroke-dashoffset": -offset });
            offset += share;
        }
        ring.createEl("strong", { text: format.format(personal.length) });
        const legend = verification.createDiv({ cls: "amh-health-legend" });
        for (const [key, label, tone, count] of slices) {
            const chip = button(legend, label + " · " + format.format(count), () => openNotes({ verification: key }), "amh-pill");
            chip.dataset.tone = tone;
        }
        const feedback = this.data.diagnostics.feedback_counts;
        const recall = verification.createDiv({ cls: "amh-health-chart-footer" });
        recall.createEl("div", { cls: "amh-muted", text: t("召回反馈事件", "Recall feedback events") });
        if (feedback) {
            const total = feedback.helpful + feedback.misleading;
            const labels = [
                [t("有用", "Helpful"), feedback.helpful, "allow"],
                [t("误导", "Misleading"), feedback.misleading, "deny"],
            ];
            const feedbackLabels = recall.createDiv({ cls: "amh-pills" });
            for (const [label, count, tone] of labels) badge(feedbackLabels, label + " " + format.format(count), tone);
            meter(recall, labels.map(([, count, tone]) => [ratio(count, total), tone]),
                labels.map(([label, count]) => label + " " + count).join(" · "));
        } else empty(recall, t("反馈暂不可用", "Feedback unavailable"));

        const freshness = panelSection(grid, t("记忆年龄分布", "Memory age"));
        freshness.createDiv({ cls: "amh-muted", text: t("按验证、观察或笔记日期计", "Based on validation, observation, or note date") });
        const columns = freshness.createDiv({ cls: "amh-health-columns" });
        const ages = ageChoices(t).map(([key, label, tone]) =>
            [key, label, tone, personal.filter(item => memoryAge(item.age_days) === key).length]);
        const max = Math.max(1, ...ages.map(([, , , count]) => count));
        for (const [key, label, tone, count] of ages) {
            const column = button(columns, "", () => openNotes({ age: key }), "amh-health-column");
            column.dataset.tone = tone;
            const rail = column.createEl("span", { cls: "amh-column-rail", attr: { "aria-hidden": "true" } });
            rail.createEl("span", { attr: { style: "height: " + ratio(count, max) + "%" } });
            column.createEl("strong", { text: format.format(count) });
            column.createEl("span", { text: label });
        }
        const overdue = personal.filter(item => item.stale_warning).length;
        button(freshness, t(`按策略已超期 · ${overdue}`, `Overdue under vault policy · ${overdue}`),
            () => openNotes({ hygiene: "stale" }));

        const hygiene = panelSection(grid, t("巡检覆盖与流转", "Hygiene and pipeline"));
        const { nodes = {}, edges = [] } = this.data.lineage;
        const linked = new Set(edges.flatMap(edge => [edge.from, edge.to]));
        const conflicted = new Set(this.data.conflicts.flatMap(group => group.items.map(item => item.path)));
        const metrics = [
            [t("有关联血缘", "Linked lineage"), personal.filter(item => linked.has(item.path)).length, "project"],
            [t("有正文摘要", "Text excerpt"), personal.filter(item => nodes[item.path]?.summary).length, "capture"],
            [t("无已记录冲突", "No recorded conflict"), personal.filter(item => !conflicted.has(item.path)).length, "allow"],
            [t("巡检无异常", "Inspection clear"), personal.filter(item => !item.flagged).length, "allow"],
        ];
        this.renderBars(hygiene, metrics, personal.length);
        const flow = hygiene.createDiv({ cls: "amh-health-chart-footer" });
        flow.createEl("strong", { text: t("各阶段库存", "Inventory by stage") });
        const openSources = () => {
            this.lineageFocus = Object.keys(nodes).find(key => nodes[key].layer === "source") || "";
            this.changeTab("lineage");
        };
        const stages = [
            [t("来源", "Sources"), Object.values(nodes).filter(node => node.layer === "source").length, "project", openSources],
            [t("待审采集", "Pending captures"), this.data.captures.length, "capture", () => this.changeTab("review", "captures")],
            [t("待审提案", "Pending proposals"), this.data.proposals.length, "reference", () => this.changeTab("review", "proposals")],
            [t("个人正式记忆", "Personal canonical"), personal.length, "allow", () => openNotes({})],
        ];
        const stageTotal = stages.reduce((sum, [, count]) => sum + count, 0);
        meter(flow, stages.map(([, count, tone]) => [ratio(count, stageTotal), tone]),
            stages.map(([label, count]) => label + " " + count).join(" · "));
        this.renderBars(flow, stages, stageTotal);
    }

    renderHealth(parent) {
        const { diagnostics, active_memories: active, action_summary: actions } = this.data;
        const t = this.t;
        const personal = active.filter(item => item.layer !== "team");
        const stale = personal.filter(item => item.stale_warning)
            .sort((a, b) => b.stale_warning.days_since - a.stale_warning.days_since || a.path.localeCompare(b.path));
        const suppressed = diagnostics.auto_suppressed_from_pack || [];
        const inbox = inboxBrief(this.data, this.locale);

        parent.addClass("amh-health");
        this.renderHealthCharts(parent, personal);
        const diagnosis = this.diagnosticSection(parent, t("总体运行态势诊断", "Overall operating diagnosis"), "amh-focus");
        const operating = {
            pack: t("已有默认上下文召回的运行记录。", "Default context recall has run."),
            on_demand: t("已记录按需召回，默认上下文召回仍待观察。", "On-demand recall has run. Default context recall is still unobserved."),
            unobserved: t("等待首次召回记录。", "Awaiting the first recall record."),
        };
        const matrix = diagnosis.createDiv({ cls: "amh-status-matrix" });
        const emergency = this.emergencyBrief();
        for (const [label, value, tone] of [
            [t("召回", "Recall"), operating[diagnostics.recall_state] || "—", diagnostics.recall_state === "pack" ? "allow" : "reference"],
            [t("熔断", "Circuit breaker"), emergency.headline, emergency.tone],
            [t("自动降噪", "Context exclusions"), diagnostics.error ? "—" : String(suppressed.length), "project"],
            [t("保鲜预警", "Overdue notes"), String(stale.length), stale.length ? "reference" : "allow"],
        ]) {
            const cell = matrix.createDiv();
            cell.createDiv({ cls: "amh-muted", text: label });
            badge(cell, value, tone);
        }
        if (diagnostics.error) diagnosis.createDiv({ cls: "amh-error", text: diagnostics.error, attr: { role: "alert" } });
        const links = diagnosis.createDiv({ cls: "amh-actions" });
        if (actions.flagged_count) {
            button(links, t("查看异常记忆", "Inspect flagged notes"), () => this.changeTab("active", null, "flagged"));
        }
        if (diagnostics.recent_lifecycle_changes) {
            button(links, t("查看演化时间线", "Open timeline"), () => this.changeTab("timeline"));
        }

        const filtering = this.diagnosticSection(parent, t("上下文自动降噪", "Automatic context filtering"));
        filtering.createEl("p", { text: t(
            "反复进入默认上下文却缺少深读或有用反馈的非规则内容，以及反复出现的脱敏占位符，会自动移出 context_pack 的默认注入。原条目仍可按权限搜索与读取。",
            "Non-rule content repeatedly included without a follow-up read or helpful feedback, and repeatedly shown redacted references, are omitted from default context_pack injection. The original entries remain searchable and readable subject to access policy.") });
        if (!suppressed.length && !diagnostics.error) {
            filtering.createEl("p", { text: t("当前没有达到自动降噪条件的条目。", "No entries currently meet the automatic filtering criteria.") });
        }
        for (const item of suppressed) {
            const story = filtering.createEl("article", { cls: "amh-story" });
            const heading = story.createEl("h3");
            const canOpen = packNotePath(item.path);
            if (canOpen) button(heading, item.title, () => this.openNote(item.path), "amh-link amh-title-link");
            else heading.createEl("span", { text: item.title });
            const clients = Object.keys(item.reasons?.blind_reference || {});
            if (clients.length) {
                const names = clients.join(t("、", ", "));
                story.createEl("p", { text: t(
                    `${names} 反复收到脱敏占位符，尚无授权深读或有用反馈。`,
                    `${names} repeatedly received a redacted reference with no authorized follow-up read or helpful feedback.`) });
            }
            if (item.reasons?.low_utility) {
                story.createEl("p", { text: t(
                    "反复进入默认上下文，尚无深读或有用反馈。",
                    "Repeatedly included in default context, with no follow-up read or helpful feedback recorded.") });
            }
            const row = story.createDiv({ cls: "amh-actions" });
            badge(row, t("已自动静默 · 保留按需检索", "Automatically silenced · Available on demand"), "reference");
            if (canOpen && (validId(item.id) || item.id === item.path)) {
                button(row, t("恢复默认注入", "Restore default injection"), () => this.reload(false,
                    ["hygiene", "feedback", item.id, "--helpful", "--json"],
                    t("已恢复默认注入资格，仍按访问权限和上下文预算选取。", "Default injection eligibility restored, subject to access rules and context budget."))).disabled = this.busy;
            }
        }

        const evidence = this.diagnosticSection(parent, t("自动召回反馈与实测证据流", "Automatic recall feedback and verification evidence"));
        this.renderEvidence(evidence, diagnostics, personal);
        this.renderEpisodeFeedback(evidence);
        const target = personal.find(item => item.path === this.plugin.activeNotePath);
        const current = evidence.createDiv({ cls: "amh-note-override" });
        current.createEl("strong", { text: t("当前笔记人工判定", "Manual verdict for the current note") });
        if (target && feedbackAllowed(target)) {
            const row = current.createDiv({ cls: "amh-actions" });
            button(row, target.title, () => this.openNote(target.path), "amh-link");
            this.feedbackButtons(row, target, true);
        } else {
            current.createEl("p", { text: t("可对当前打开的正式记忆补充人工判定。", "A manual verdict is available while a canonical memory is open.") });
        }

        const freshness = this.diagnosticSection(parent, t("知识保鲜、待审积压与启动安全", "Memory freshness, review backlog and startup safety"));
        freshness.createEl("p", { text: t(
            "规则与长期偏好保留搜索排序。超期且缺少近期验证或有效反馈的事实与推断会在关键词搜索中温和下沉。请核对来源，对已失效的条目发起撤回。",
            "Rules and long-term preferences retain their search ranking. Overdue factual and inferred notes without recent validation or helpful feedback rank lower in keyword search. Check the source and recall entries that no longer apply.") });
        if (!stale.length) freshness.createEl("p", { text: t("巡检范围内没有超期记忆。", "No overdue memories were found in this inspection.") });
        this.renderRenewals(freshness);
        for (const [key, zh, en] of STALE_GROUPS) {
            const items = stale.filter(item => (item.stale_group || "other") === key);
            if (!items.length) continue;
            const section = this.healthSection(freshness, key, t(zh, en), key === "decay");
            for (const item of items) {
                const row = section.createDiv({ cls: "amh-health-row" });
                row.createEl("strong", { text: item.title });
                const status = {
                    protected: t("系统已保护搜索排序。", "Search ranking remains protected."),
                    demoted: t("系统已温和降低关键词搜索排序。", "Keyword search ranking has been lowered slightly."),
                    validated: t("已有有用反馈，系统保留搜索排序。", "Helpful feedback has preserved its search ranking."),
                };
                row.createEl("p", { text: status[item.freshness_state] || t("已超过复核周期，可核对原笔记。", "The review interval has passed. Check the original note.") });
                const buttons = row.createDiv({ cls: "amh-actions" });
                if (canonicalPath(item.path)) button(buttons, t("打开笔记", "Open note"), () => this.openNote(item.path));
                if (key !== "protected" && feedbackAllowed(item)) {
                    button(buttons, t("预览安全续期", "Preview safe renewal"), () => this.previewRenewals(item.id)).disabled = this.busy;
                }
                if (canonicalPath(item.path) && item.path.startsWith("wiki/") && validId(item.id)) {
                    button(buttons, t("撤回过时记忆", "Recall outdated memory"), () => this.confirmRecall(item)).disabled = this.busy;
                }
            }
        }
        this.renderTriage(freshness, inbox);

        const startup = freshness.createDiv({ cls: "amh-health-subsection" });
        startup.createEl("h3", { text: t("客户端启动规则", "Client startup rules") });
        const startupStatus = {
            ok: t("已检查的启动规则均低于大小告警水位，未发现体积导致的截断风险。", "All checked startup rules are within the size budget. No size-related truncation risk was found."),
            warning: t("部分启动规则接近或超过大小水位，客户端可能读不全。", "Some startup rules approach or exceed the size budget and may be truncated by their clients."),
            unobserved: t("尚未找到可检查的启动规则。", "No startup rules were available to check."),
        };
        startup.createEl("p", { text: startupStatus[diagnostics.startup_state] || t("启动文件检查暂不可用。", "Startup-file checks are temporarily unavailable.") });
        for (const file of diagnostics.startup_warnings || []) {
            const detail = file.level === "high"
                ? t("超过高水位，客户端可能截断。", "Above the high-water mark. The client may truncate it.")
                : t("接近宿主读取上限。", "Approaching the client's read limit.");
            startup.createEl("p", { text: `${file.path} · ${detail} ${t("可将细节移到链接笔记。", "Move details into a linked note.")}` });
        }
    }

    diagnosticSection(parent, title, extraClass = "") {
        const section = parent.createEl("section", { cls: `amh-diagnostic ${extraClass}`.trim() });
        section.createEl("h2", { text: title });
        return section;
    }

    renderTriage(parent, inbox) {
        const t = this.t;
        const section = parent.createDiv({ cls: "amh-health-subsection" });
        section.createEl("h3", { text: t("提案与采集收件箱", "Proposals and captures") });
        section.createEl("p", { text: inbox.detail });
        const actions = section.createDiv({ cls: "amh-actions" });
        button(actions, inbox.highRisk ? inbox.headline : t("前往待审审批台", "Go to review desk"),
            () => this.openReviewInbox(inbox), inbox.highRisk ? "amh-button amh-risk-action" : "amh-button");
        button(actions, t("打开待审表", "Open inbox table"), () => this.openNote(REVIEW_INBOX));
        if (this.data.captures.length) {
            button(actions, t("查看采集队列", "Review captures"), () => this.changeTab("review", "captures"));
        }
        if (!this.data.proposals.length) return;
        const pending = this.healthSection(section, "pending", t("待审提案", "Pending proposals"));
        for (const item of this.data.proposals) {
            const row = pending.createDiv({ cls: "amh-health-row" });
            button(row, item.title, () => this.openNote(item.path), "amh-link");
            if (proposalKeyAllowed(item)) {
                if (item.approval_target) button(row, t("批准", "Approve"), () => this.confirmReview(item, "approve")).disabled = this.busy;
                button(row, t("驳回", "Reject"), () => this.confirmReview(item, "reject")).disabled = this.busy;
            }
        }
    }

    healthSection(parent, key, title, expanded = false) {
        const section = parent.createEl("details", { cls: "amh-health-section" });
        section.open = this.openHealthSections.get(key) ?? expanded;
        section.createEl("summary", { text: title });
        section.addEventListener("toggle", () => this.openHealthSections.set(key, section.open));
        return section;
    }

    renderEvidence(parent, diagnostics, personal) {
        const t = this.t;
        parent.createEl("p", { text: t(
            "系统会记录召回后的授权深读作为弱信号，追踪被替代或撤回的近期召回，并接收 Agent 实测避坑或踩坑后提交的证据。",
            "The system records authorized follow-up reads as a weak signal, tracks recent recalls of memories that were replaced or withdrawn, and accepts evidence when an agent verifies a memory in practice.") });
        const trust = {
            helpful: t("已记录有用反馈。", "Helpful feedback has been recorded."),
            misleading: t("已有误导反馈，结合实测或流转证据核对原笔记。", "Misleading feedback has been recorded. Check the original notes against the evidence."),
            unobserved: t("尚无反馈对召回内容给出有效或误导的判定。", "No feedback has yet marked recalled content as helpful or misleading."),
        };
        if (trust[diagnostics.feedback_state]) parent.createEl("p", { text: trust[diagnostics.feedback_state] });
        if (diagnostics.followup_reads_observed) parent.createEl("p", { text: t(
            "已记录召回后的授权深读信号。", "Authorized follow-up reads have been observed.") });
        const evidence = diagnostics.evidence_stories || [];
        if (!evidence.length && !diagnostics.error) {
            const paused = ["restricted", "shutdown"].includes(this.data.emergency?.mode);
            parent.createEl("p", { text: paused ? t(
                "熔断限制了 Agent 自动回写。仍可预览已导入会话的归因结果。",
                "The circuit breaker is pausing automatic agent reports. Attribution for imported sessions can still be previewed.") : t(
                "自动反馈已就绪。实测验证回写或符合条件的替代与撤回发生后，证据会出现在这里。也可扫描已导入的会话。",
                "Automatic feedback is ready. Verified agent reports and qualifying replacements or withdrawals will appear here. You can also scan imported sessions.") });
        }
        for (const item of evidence) {
            const story = parent.createEl("article", { cls: "amh-story" });
            story.createEl("h3", { text: item.title || item.id });
            const actor = item.agent || t("系统", "The system");
            const lifecycle = item.signal_source === "lifecycle_correction";
            const outcome = item.verdict === "helpful"
                ? t(`${actor} 的实测验证表明，这条记忆有效。`, `${actor} verified this memory in practice.`)
                : t(`${actor} 的实测验证发现，这条记忆可能误导。`, `${actor} found in practice that this memory may mislead.`);
            story.createEl("p", { text: lifecycle ? t(
                "这条记忆在近期被召回，随后被替代、撤回或纠正。系统已自动记录过时反馈。",
                "This memory was recalled recently and then replaced, withdrawn or corrected. The system logged it as outdated.") : outcome });
            story.createEl("p", { text: t("证据依据　", "Evidence — ") + item.evidence });
            const actions = story.createDiv({ cls: "amh-actions" });
            if (canonicalPath(item.path)) button(actions, t("打开证据对应笔记", "Open source note"), () => this.openNote(item.path));
            if (personal.some(note => note.id === item.id && note.path === item.path)) this.feedbackButtons(actions, item, true);
        }
        const flagged = diagnostics.top_misleading || [];
        if (flagged.length) {
            const list = this.healthSection(parent, "misleading", t("待核对的误导反馈", "Misleading feedback to review"));
            for (const { id } of flagged) {
                const row = list.createDiv({ cls: "amh-health-row" });
                const item = personal.find(note => note.id === id);
                if (item) button(row, item.title, () => this.openNote(item.path), "amh-link");
                else if (validId(id) || canonicalPath(id)) button(row, id, () => this.plugin.runCommand(async () => {
                    const note = await this.plugin.inspectNote(id);
                    if (note.found) this.openNote(note.path);
                    else new Notice(t("未找到记忆　", "Memory not found — ") + id);
                }), "amh-link");
                else row.createEl("code", { text: id });
                row.createEl("p", { text: t("这条记忆曾收到误导反馈，可打开原笔记核对。", "This memory received misleading feedback. Check the original note.") });
            }
        }
    }

    renderRenewals(parent) {
        const t = this.t;
        const actions = parent.createDiv({ cls: "amh-actions" });
        button(actions, t("预览安全续期", "Preview safe renewal"), () => this.previewRenewals()).disabled = this.busy;
        const preview = this.renewalPreview;
        if (!preview) return;
        const eligible = preview.eligible;
        const notes = this.data.active_memories;
        if (this.renewalTarget && !eligible.some(item => item.id === this.renewalTarget)) {
            const title = notes.find(item => item.id === this.renewalTarget)?.title || this.renewalTarget;
            parent.createEl("p", { text: t(`《${title}》当前未达到续期所需的验证条件。`,
                `“${title}” does not currently meet the verification criteria for renewal.`) });
        }
        parent.createDiv({ cls: "amh-muted", text: eligible.length
            ? t(`根据已有验证信号，这些笔记可续期至验证日期 ${preview.last_validated_at}。`,
                `Existing verification signals allow these notes to be renewed to ${preview.last_validated_at}.`)
            : t("当前没有符合安全续期条件的笔记。", "No notes currently qualify for safe renewal.") });
        if (!eligible.length) return;
        const list = parent.createEl("ul", { cls: "amh-renewal-list" });
        const ordered = [...eligible].sort((a, b) => Number(b.id === this.renewalTarget) - Number(a.id === this.renewalTarget));
        for (const item of ordered) {
            const row = list.createEl("li");
            const title = notes.find(note => note.id === item.id)?.title || item.id;
            button(row, title, () => this.openNote(item.path), "amh-link");
            const date = item.last_validated_at || t("未知", "unknown");
            row.createEl("span", { text: t(` 已积累足够的召回与有用反馈，上次验证日期为 ${date}。`,
                ` Recall and helpful feedback met the criteria. Last verified: ${date}.`) });
        }
        button(actions, t("确认应用续期", "Confirm renewal"), () => this.applyRenewals(preview), "amh-button mod-cta").disabled = this.busy;
    }

    renderEpisodeFeedback(parent) {
        const t = this.t;
        const actions = parent.createDiv({ cls: "amh-actions" });
        button(actions, t("预览历史会话自动归因", "Preview attribution for imported sessions"), async () => {
            this.episodePreview = null;
            const result = await this.reload(false, ["hygiene", "auto-feedback", "--json"]);
            if (!this.closed) {
                this.episodePreview = result;
                this.render();
            }
        }).disabled = this.busy;
        const preview = this.episodePreview;
        if (!preview) return;
        parent.createDiv({ cls: "amh-muted", text: preview.candidates.length
            ? t("以下验证结果已归因到具体笔记，可以核对后应用。", "These verification results were attributed to specific notes and can be applied after review.")
            : t("该批会话没有发现可归因的验证结果。", "No verification results could be attributed in these sessions.") });
        if (!preview.candidates.length) return;
        const list = parent.createEl("ul", { cls: "amh-renewal-list" });
        for (const item of preview.candidates) {
            const title = this.data.active_memories.find(note => note.id === item.memory_id)?.title || item.memory_id;
            const helpful = item.verdict === "helpful";
            list.createEl("li", { text: t(
                `会话证据表明《${title}》${helpful ? "有效" : "可能误导"}。依据　${item.evidence}`,
                `Session evidence suggests “${title}” ${helpful ? "was helpful" : "may mislead"}. Evidence — ${item.evidence}`) });
        }
        if (!/^[0-9a-f]{64}$/.test(preview.preview_revision || "")) return;
        button(actions, t("确认应用会话反馈", "Confirm session feedback"), async () => {
            if (this.busy || this.closed || this.episodePreview !== preview) return;
            this.episodePreview = null;
            const result = await this.reload(false, ["hygiene", "auto-feedback", "--apply",
                "--if-preview", preview.preview_revision, "--json"]);
            if (result) new Notice(t("已应用会话反馈", "Session feedback applied"));
        }, "amh-button mod-cta").disabled = this.busy;
    }

    async previewRenewals(target = null) {
        if (this.busy || this.closed) return;
        this.renewalPreview = null;
        this.renewalTarget = target;
        const preview = await this.reload(false, ["evolve", "renew", "--json"]);
        if (!this.closed) {
            this.renewalPreview = preview;
            this.render();
        }
    }

    async applyRenewals(preview) {
        if (this.busy || this.closed || this.renewalPreview !== preview || !preview.eligible.length
                || !/^[0-9a-f]{64}$/.test(preview.preview_revision || "")) return;
        this.renewalPreview = null;
        const result = await this.reload(true, ["evolve", "renew", "--apply", "--if-preview", preview.preview_revision, "--json"]);
        if (result) new Notice(this.t("已应用安全续期", "Safe renewal applied"));
    }

    emergencyBrief() {
        const t = this.t;
        const mode = this.data.emergency?.mode;
        if (mode === "shutdown") return { tone: "deny", headline: t("Agent 工具已暂停", "Agent tools are shut down") };
        if (mode === "restricted") return { tone: "reference", headline: t("已限制 Agent 访问", "Agent access is restricted") };
        return { tone: "allow", headline: t("正常放行", "Normal operation") };
    }

    renderOverview(parent) {
        const t = this.t;
        const { active_memories: active, proposals, captures, conflicts, diagnostics, telemetry, action_summary: actions } = this.data;
        const personal = active.filter(item => item.layer !== "team");
        const overdue = personal.filter(item => item.stale_warning).length;
        const flagged = personal.filter(item => item.flagged).length;
        const pending = proposals.length + captures.length;
        const levels = actions.pending_by_tier;
        const feedback = diagnostics.feedback_counts;
        const openNotes = (hygiene = "") => {
            this.activeFilters = noteFilters();
            this.changeTab("active", null, hygiene);
        };
        const openQueue = (queue, highRisk = false) => this.openReviewInbox({ queue, highRisk });
        const number = value => new Intl.NumberFormat(this.locale).format(value);
        const kpis = parent.createDiv({ cls: "amh-kpis" });
        const cards = [
            [t("正式记忆", "Canonical memory"), active.length, t("个人与团队", "Personal and team"), "project",
                [[ratio(personal.length, active.length), "project"], [ratio(active.length - personal.length, active.length), "capture"]],
                t("个人 " + personal.length + " / 团队 " + (active.length - personal.length), "Personal " + personal.length + " / Team " + (active.length - personal.length)), () => openNotes()],
            [t("待审提案", "Pending proposals"), proposals.length, "L3 · " + number(levels.L3), levels.L3 ? "deny" : "reference",
                [["L3", "deny"], ["L2", "reference"], ["L1", "allow"]].map(([key, tone]) =>
                    [ratio(levels[key], proposals.length), tone]),
                "L3 " + levels.L3 + " / L2 " + levels.L2 + " / L1 " + levels.L1, () => openQueue("proposals")],
            [t("待分拣采集", "Captures to triage"), captures.length, t("收件箱", "Inbox"), "capture",
                [[ratio(captures.length, pending), "capture"]], t("待审项中的采集占比", "Capture share of the inbox"), () => openQueue("captures")],
            [t("巡检异常", "Inspection flags"), flagged, t("超期 " + overdue, "Overdue " + overdue), flagged ? "reference" : "allow",
                [[ratio(flagged, personal.length), "reference"]], t("个人记忆异常占比", "Flagged share of personal memory"), () => openNotes("flagged")],
        ];
        for (const [label, value, status, tone, segments, meterLabel, open] of cards) {
            const tile = button(kpis, "", open, "amh-kpi");
            tile.dataset.tone = tone;
            tile.createEl("span", { cls: "amh-kpi-label", text: label });
            tile.createEl("strong", { cls: "amh-kpi-value", text: number(value) });
            badge(tile, status, tone);
            meter(tile, segments, meterLabel);
        }

        const deck = parent.createDiv({ cls: "amh-deck" });
        const instruments = panelSection(deck, t("治理仪表", "Governance telemetry"), "amh-gauge-panel");
        const gauges = instruments.createDiv({ cls: "amh-gauges" });
        for (const [label, value, total, tone, action] of [
            [t("巡检通过", "Inspection clear"), personal.length - flagged, personal.length, "project", () => openNotes("flagged")],
            [t("个人记忆未超期", "Personal memories within review interval"), personal.length - overdue, personal.length, "allow", () => openNotes("stale")],
            [t("有用反馈占比", "Helpful feedback share"), feedback?.helpful, feedback && feedback.helpful + feedback.misleading,
                "capture", () => this.changeTab("health")],
            [t("高风险提案占比", "High-risk proposal share"), levels.L3, proposals.length, levels.L3 ? "deny" : "allow",
                () => openQueue("proposals", true)],
        ]) {
            this.renderGauge(gauges, label, value, total, tone, action);
        }
        this.renderQueuePreview(deck, proposals, captures, conflicts);

        const grid = parent.createDiv({ cls: "amh-distributions" });
        const architecture = panelSection(grid, t("记忆分层", "Memory layers"));
        const rules = personal.filter(item => ["project_rule", "pitfall"].includes(item.type) ||
            ["hard_rule", "project_rule"].includes(item.authority_level)).length;
        const buckets = [
            [t("A 区 · 正式记忆", "Zone A · Canonical"), personal.length - rules, "project"],
            [t("A 区 · 规则 / 踩坑", "Zone A · Rules / pitfalls"), rules, "allow"],
            [t("团队记忆", "Team memory"), active.length - personal.length, "capture"],
            ...(Number.isInteger(telemetry?.source_notes) ? [[t("B 区 · 来源与采集笔记", "Zone B · Source and capture notes"),
                telemetry.source_notes, "capture"]] : []),
            [t("待审采集", "Pending captures"), captures.length, "capture", () => openQueue("captures")],
            [t("待审提案", "Pending proposals"), proposals.length, "reference", () => openQueue("proposals")],
        ];
        const total = buckets.reduce((sum, [, count]) => sum + count, 0);
        meter(architecture, buckets.map(([, count, tone]) => [ratio(count, total), tone]),
            buckets.map(([label, count]) => label + " " + number(count)).join(" · "));
        this.renderBars(architecture, buckets, total);

        const topics = panelSection(grid, t("记忆分布", "Memory distribution"));
        const modes = topics.createDiv({ cls: "amh-pills" });
        const chart = topics.createDiv();
        const controls = new Map();
        const draw = () => {
            chart.empty();
            for (const [key, control] of controls) control.setAttribute("aria-pressed", String(key === this.distributionKey));
            const series = distribution(active, this.distributionKey);
            const rows = series.map(([name, count]) => [
                name || t("未标记", "Unassigned"), count, "project",
                name ? () => {
                    this.activeFilters = { ...noteFilters(), [this.distributionKey === "project" ? "project" : "topic"]: name };
                    this.changeTab("active");
                } : null,
            ]);
            this.renderBars(chart, rows, series[0]?.[1]);
        };
        for (const [key, label] of [["project", t("项目", "Projects")], ["topic_key", t("主题", "Topics")]]) {
            controls.set(key, selectButton(modes, label, this.distributionKey === key, () => {
                this.distributionKey = key;
                draw();
            }));
        }
        draw();

        const agent = panelSection(grid, t("Agent 召回活动", "Agent recall activity"));
        agent.createDiv({ cls: "amh-muted", text: t("已记录的上下文包 · 按 Agent", "Recorded context packs by agent") });
        const traffic = Object.entries(telemetry?.packs_by_agent || {}).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
        this.renderBars(agent, traffic.map(([id, count]) => [
            id || t("未标记", "Unassigned"), count, "allow",
            this.data.agents.some(item => item.id === id) ? () => {
                this.agent = id;
                this.access = "";
                this.changeTab("exposure");
            } : null,
        ]), traffic[0]?.[1]);

        const verification = panelSection(grid, t("证据与反馈", "Evidence and feedback"));
        verification.createDiv({ cls: "amh-muted", text: t("反馈事件 · 实测是其中的子集", "Feedback events · verified is a subset") });
        if (feedback) this.renderBars(verification, [
            [t("有用", "Helpful"), feedback.helpful, "allow"],
            [t("误导", "Misleading"), feedback.misleading, "deny"],
            [t("实测反馈", "Verified feedback"), feedback.verified, "project"],
        ], feedback.helpful + feedback.misleading);
        else empty(verification, t("反馈遥测暂不可用", "Feedback telemetry unavailable"));
        const inferred = active.filter(item => item.authority_level === "inferred").length;
        const inference = verification.createDiv({ cls: "amh-evidence-foot" });
        badge(inference, t("推断记忆 " + number(inferred), "Inferred memories " + number(inferred)), "capture");
    }

    renderGauge(parent, label, value, total, tone, action) {
        const t = this.t;
        const percent = ratio(value, total);
        const gauge = button(parent, "", action, "amh-gauge");
        gauge.dataset.tone = tone;
        gauge.createEl("span", { cls: "amh-gauge-label", text: label });
        const graphic = gauge.createEl("span", { cls: "amh-dial", attr: { "aria-hidden": "true" } });
        const svg = svgNode(graphic, "svg", { viewBox: "0 0 128 78", focusable: "false" });
        const arc = "M 12 66 A 52 52 0 0 1 116 66";
        svgNode(svg, "path", { class: "amh-dial-track", d: arc });
        svgNode(svg, "path", { class: "amh-dial-ticks", d: "M 21 66 A 43 43 0 0 1 107 66", pathLength: 100, "stroke-dasharray": "1 4" });
        if (percent > 0) {
            svgNode(svg, "path", { class: "amh-dial-fill", d: arc, pathLength: 100, "stroke-dasharray": percent + " 100" });
            const angle = Math.PI * (1 - percent / 100);
            svgNode(svg, "circle", { class: "amh-dial-pin", r: 3.2, cx: 64 + 52 * Math.cos(angle), cy: 66 - 52 * Math.sin(angle) });
        }
        const display = graphic.createEl("strong", { text: percent === null ? "—" : new Intl.NumberFormat(this.locale, {
            style: "percent", maximumFractionDigits: 1,
        }).format(percent / 100) });
        gauge.createEl("span", { cls: "amh-gauge-detail", text: percent === null ? t("无样本", "No sample") : value + " / " + total });
        if (percent !== null) {
            gauge.setAttribute("aria-label", label + " · " + display.textContent + " · " + value + " / " + total);
        }
    }

    renderBars(parent, rows, total) {
        const t = this.t;
        if (!rows.length) {
            empty(parent, t("暂无记录", "No records"));
            return;
        }
        const draw = (list, entries) => {
            for (const [label, count, tone, open] of entries) {
                const row = open ? button(list, "", open, "amh-bar-row") : list.createDiv({ cls: "amh-bar-row" });
                row.createEl("span", { text: label, cls: "amh-bar-label" });
                row.createEl("strong", { text: new Intl.NumberFormat(this.locale).format(count), cls: "amh-bar-count" });
                const bar = meter(row, [[ratio(count, total), tone]], label);
                bar.setAttribute("aria-hidden", "true");
            }
        };
        draw(parent.createDiv({ cls: "amh-bars" }), rows.slice(0, 6));
        if (rows.length > 6) {
            const more = parent.createEl("details", { cls: "amh-bars-more" });
            more.createEl("summary", { text: t("其余 " + (rows.length - 6) + " 项", (rows.length - 6) + " more") });
            draw(more.createDiv({ cls: "amh-bars" }), rows.slice(6));
        }
    }

    renderQueuePreview(parent, proposals, captures, conflicts) {
        const t = this.t;
        const section = panelSection(parent, t("行动队列", "Action queue"), "amh-queue-preview");
        const inbox = inboxBrief(this.data, this.locale);
        const proposalsFirst = [...proposals].sort((a, b) => (b.tier || "").localeCompare(a.tier || "") ||
            String(b.created_at || "").localeCompare(String(a.created_at || "")));
        const recentCaptures = [...captures].sort((a, b) => String(b.captured_at || "").localeCompare(String(a.captured_at || "")));
        const list = section.createDiv({ cls: "amh-queue-peek" });
        const slots = proposalsFirst.length && recentCaptures.length ? 2 : 3;
        for (const [queue, items] of [["proposals", proposalsFirst.slice(0, slots)], ["captures", recentCaptures.slice(0, 3 - Math.min(slots, proposalsFirst.length))]]) {
            for (const item of items) {
                const row = button(list, "", () => this.openReviewItem(queue, item), "amh-queue-card");
                const tier = REVIEW_TIERS[item.tier];
                row.dataset.tone = tier?.tone || "capture";
                badge(row, tier ? item.tier : t("采集", "Capture"), tier?.tone || "capture");
                row.createEl("strong", { text: item.title });
                row.createEl("span", { cls: "amh-muted", text: [item.type, item.project].filter(Boolean).join(" · ") });
                const glyph = row.createEl("span", { cls: "amh-queue-arrow", attr: { "aria-hidden": "true" } });
                setIcon(glyph, "arrow-up-right");
            }
        }
        if (!proposals.length && !captures.length) empty(list, inbox.headline);
        const links = section.createDiv({ cls: "amh-actions" });
        button(links, inbox.highRisk ? inbox.headline : t("待审批分拣", "Review triage"), () => this.openReviewInbox(inbox),
            inbox.highRisk ? "amh-button amh-risk-action" : "amh-button");
        button(links, t("冲突待裁决", "Conflict resolution") + " · " + conflicts.length, () => this.changeTab("conflicts"));
    }

    pills(parent, choices, value, change) {
        const row = parent.createDiv({ cls: "amh-pills" });
        for (const [key, label] of choices) {
            selectButton(row, label, value === key, () => change(key));
        }
    }

    filterNotes(parent, notes, filters, renderList, { withHygiene = false, review } = {}) {
        const controls = parent.createDiv({ cls: "amh-controls" });
        const fields = controls.createDiv({ cls: "amh-fields" });
        const search = fields.createEl("input", {
            value: filters.search,
            attr: { type: "search", "aria-label": "搜索记忆", placeholder: "搜索标题、摘要或 ID" },
        });
        const projects = [...new Set(notes.map(note => note.project).filter(Boolean))].sort();
        const project = fields.createEl("select", { attr: { "aria-label": "按项目筛选" } });
        project.createEl("option", { value: "", text: "全部项目" });
        for (const name of projects) project.createEl("option", { value: name, text: name });
        if (!projects.includes(filters.project)) filters.project = "";
        project.value = filters.project;
        let topic;
        if (withHygiene) {
            const topics = [...new Set(notes.map(note => note.topic_key).filter(Boolean))].sort();
            topic = fields.createEl("select", { attr: { "aria-label": this.t("按主题筛选", "Filter by topic") } });
            topic.createEl("option", { value: "", text: this.t("全部主题", "All topics") });
            for (const name of topics) topic.createEl("option", { value: name, text: name });
            if (!topics.includes(filters.topic)) filters.topic = "";
            topic.value = filters.topic;
        }
        const levels = new Set([...SENSITIVITIES, ...notes.map(note => note.sensitivity).filter(Boolean)]);
        const choices = [["", "全部"], ...[...levels].map(level => [level, level])];
        const drawPills = () => {
            filterRow.empty();
            this.pills(filterRow, choices, filters.sensitivity, value => {
                filters.sensitivity = value;
                drawPills();
                update(true);
            });
        };
        const filterRow = controls.createDiv();
        if (withHygiene) {
            for (const [key, label, choices] of [
                ["verification", this.t("核验状态", "Verification"), verificationChoices(this.t)],
                ["age", this.t("记忆年龄", "Memory age"), ageChoices(this.t)],
            ]) {
                const dropdown = fields.createEl("select", { attr: { "aria-label": label } });
                dropdown.createEl("option", { value: "", text: this.t("全部", "All") + " · " + label });
                for (const [value, name] of choices) dropdown.createEl("option", { value, text: name });
                dropdown.value = filters[key];
                dropdown.addEventListener("change", () => {
                    filters[key] = dropdown.value;
                    update(true);
                });
            }
            const choices = [["flagged", "⚠️ 仅看异常"], ["stale", "仅看超期预警"]];
            for (const [key, label] of choices) {
                selectButton(fields, label, key === filters.hygiene, () => {
                    filters.hygiene = key === filters.hygiene ? "" : key;
                    this.render();
                });
            }
        }
        const count = review && parent.createDiv({ cls: "amh-queue-count", attr: { role: "status" } });
        const list = parent.createDiv({ cls: "amh-list" });
        const update = (changed = false) => {
            const query = filters.search.trim().toLocaleLowerCase();
            const visible = notes.filter(note =>
                (!filters.project || note.project === filters.project)
                && (!filters.topic || note.topic_key === filters.topic)
                && (!filters.verification || (note.layer !== "team" && (note.verification || "unverified") === filters.verification))
                && (!filters.age || (note.layer !== "team" && memoryAge(note.age_days) === filters.age))
                && (!filters.sensitivity || note.sensitivity === filters.sensitivity)
                && (!filters.tier || note.tier === filters.tier)
                && (filters.hygiene !== "flagged" || note.flagged)
                && (filters.hygiene !== "stale" || note.stale_warning)
                && (!query || [note.title, note.summary, note.id].some(
                    value => String(value || "").toLocaleLowerCase().includes(query),
                )),
            );
            list.empty();
            if (count) count.setText(this.t(`显示 ${visible.length} / ${notes.length} 条`, `Showing ${visible.length} of ${notes.length}`));
            if (!visible.length) {
                if (!review) empty(list, "没有符合条件的条目。");
                else if (!notes.length) empty(list, review.empty);
                else {
                    const zero = list.createDiv({ cls: "amh-queue-empty" });
                    empty(zero, this.t("当前筛选没有匹配项。", "No results match the current filters."));
                    button(zero, this.t("清除筛选", "Clear filters"), () => review.clear());
                }
            }
            renderList(list, visible, changed);
        };
        search.addEventListener("input", () => {
            filters.search = search.value;
            update(true);
        });
        project.addEventListener("change", () => {
            filters.project = project.value;
            update(true);
        });
        topic?.addEventListener("change", () => {
            filters.topic = topic.value;
            update(true);
        });
        drawPills();
        update();
        return search;
    }

    noteBadges(parent, item) {
        const labels = parent.createEl("span", { cls: "amh-pills" });
        badge(labels, item.sensitivity, LEVEL_COLORS[item.sensitivity]);
        badge(labels, item.type);
        if (item.project) badge(labels, item.project);
        return labels;
    }

    renderReview(parent) {
        if (this.focusedStudioKey) {
            const studio = this.studios.get(this.focusedStudioKey);
            const detail = parent.createDiv({ cls: "amh-detail-pane amh-focused-detail" });
            button(detail, "返回队列", () => this.changeTab("review"));
            detail.createEl("h3", { text: studio.item.title });
            button(detail, "📄 查看原文件", () => this.openNote(studio.item.path));
            this.mountStudio(detail, studio);
            return;
        }
        const t = this.t;
        const proposals = this.queue === "proposals";
        const state = this.reviewQueues[this.queue];
        const { tier } = state.filters;
        const split = parent.createDiv({ cls: "amh-split-layout" });
        const master = split.createDiv({ cls: "amh-master-pane" });
        const detail = split.createDiv({ cls: "amh-detail-slot" });
        const toolbar = master.createDiv({ cls: "amh-review-toolbar" });
        this.pills(toolbar, [
            ["proposals", `待审批提案 (${this.data.proposals.length})`],
            ["captures", `外部采集 Captures (${this.data.captures.length})`],
        ],
            this.queue, queue => this.changeTab("review", queue));
        if (proposals) {
            const counts = this.data.action_summary.pending_by_tier;
            const segments = [["L3", "deny"], ["L2", "reference"], ["L1", "allow"]];
            meter(master, segments.map(([level, tone]) => [ratio(counts[level], this.data.proposals.length), tone]),
                segments.map(([level]) => level + " " + counts[level]).join(" · "));
            const levels = [["", t("全部级别", "All tiers")], ...Object.entries(REVIEW_TIERS)
                .map(([key, level]) => [key, `${t(...level.label)} (${counts[key]})`])];
            this.pills(master, levels, tier, value => {
                state.filters.tier = value;
                state.listScroll = 0;
                this.reviewDetailOpen = false;
                this.render();
                this.reviewSearch.focus({ preventScroll: true });
            });
        }
        if (proposals && (!tier || tier === "L1")) {
            const items = this.data.proposals.filter(item => item.tier === "L1");
            button(toolbar, `⚡ 批量批准 L1 · 全队列 ${items.length} 条`, () => {
                new BatchApprovalModal(this.app, items, () => this.reload(false,
                    ["proposals", "approve-batch", "--tier", "L1", "--confirmed", "--by", "obsidian_ui", "--json"],
                    "L1 批量审批已完成")).open();
            }).disabled = this.busy || items.length === 0;
        }
        this.reviewSearch = this.filterNotes(master, this.data[this.queue], state.filters, (list, items, changed) => {
            if (changed) state.listScroll = 0;
            this.renderReviewList(split, list, detail, items, state, proposals);
        }, {
            review: {
                empty: proposals ? t("暂无待审批提案。", "No pending proposals.") : t("暂无待审采集。", "No pending captures."),
                clear: () => {
                    state.filters = noteFilters();
                    state.listScroll = 0;
                    this.reviewDetailOpen = false;
                    this.render();
                    this.reviewSearch.focus({ preventScroll: true });
                },
            },
        });
    }

    renderReviewList(split, list, detail, items, state, proposals) {
        let selected = items.find(item => item.id === state.selectedId);
        if (!selected) this.reviewDetailOpen = false;
        selected ||= items[0];
        split.dataset.view = this.reviewDetailOpen ? "detail" : "list";
        const rows = new Map();
        const queue = list.createDiv({ cls: "amh-master-list" });
        const showDetail = (focusTitle = false) => {
            this.visibleStudio?.unmount();
            this.visibleStudio = null;
            detail.empty();
            if (!selected) return;
            const back = button(detail, this.t("← 返回列表", "← Back to list"), () => {
                this.reviewDetailOpen = false;
                split.dataset.view = "list";
                rows.get(selected.id)?.focus({ preventScroll: true });
                this.contentEl.scrollTop = state.pageScroll;
                queue.scrollTop = state.listScroll;
            }, "amh-review-back");
            const title = this.renderReviewDetail(detail, selected, proposals);
            this.reviewDetailHeading = title;
            if (focusTitle && back.getClientRects().length) {
                this.contentEl.scrollTop = 0;
                title.focus({ preventScroll: true });
            }
        };
        const markSelection = () => {
            for (const [id, card] of rows) {
                const current = id === selected?.id;
                card.classList.toggle("is-selected", current);
                card.setAttribute("aria-pressed", String(current));
            }
        };
        for (const item of items) {
            const card = queue.createEl("article", {
                cls: "amh-master-card", attr: { role: "button", tabindex: "0" },
            });
            const select = () => {
                state.selectedId = item.id;
                state.listScroll = queue.scrollTop;
                state.pageScroll = this.contentEl.scrollTop;
                selected = item;
                this.reviewDetailOpen = true;
                split.dataset.view = "detail";
                markSelection();
                showDetail(true);
            };
            card.addEventListener("click", select);
            card.addEventListener("keydown", event => {
                if (event.key !== "Enter" && event.key !== " ") return;
                event.preventDefault();
                select();
            });
            rows.set(item.id, card);
            card.createEl("h3", { text: item.title });
            const labels = this.noteBadges(card, item);
            badge(labels, item.scope || (item.project ? "project" : "global"));
            if (item.tier) badge(labels, item.tier, REVIEW_TIERS[item.tier]?.tone);
        }
        queue.addEventListener("scroll", () => {
            if (queue.getClientRects().length) state.listScroll = queue.scrollTop;
        });
        queue.scrollTop = state.listScroll;
        markSelection();
        showDetail();
    }

    renderReviewDetail(parent, item, proposals) {
        const t = this.t;
        const detail = parent.createDiv({ cls: "amh-detail-pane" });
        const tier = REVIEW_TIERS[item.tier];
        if (tier) {
            detail.dataset.tone = tier.tone;
            badge(detail, t(...tier.label), tier.tone);
        }
        const title = detail.createEl("h3", { text: item.title, attr: { tabindex: "-1" } });
        const labels = this.noteBadges(detail, item);
        const provenance = proposals ? [item.proposed_by, item.created_at] : [item.captured_by, item.captured_at];
        if (provenance.some(Boolean)) badge(labels, provenance.filter(Boolean).join(" · "));
        const context = detail.createDiv({ cls: "amh-review-context" });
        if (proposals) {
            const destination = context.createDiv({ cls: "amh-review-destination" });
            destination.createEl("strong", { text: t("批准后写入", "Write after approval") });
            if (item.approval_target) destination.createEl("code", { text: item.approval_target });
            else destination.createEl("span", { cls: "amh-muted", text: t("写入位置尚未确定", "Destination unavailable") });
        }
        const evidence = context.createDiv({ cls: "amh-review-evidence" });
        evidence.createEl("strong", { text: t("来源证据", "Source evidence") });
        const refs = item.evidence ?? (item.source_path
            ? [{ title: item.source_title || t("打开原始来源", "Open original source"), path: item.source_path }] : []);
        if (!refs.length) evidence.createEl("span", { cls: "amh-muted", text: t("此条目未附来源证据", "No source evidence attached") });
        for (const { title, path } of refs) {
            if (path) button(evidence, title, () => this.openNote(path), "amh-evidence-link");
            else evidence.createEl("span", { cls: "amh-muted", text: t(
                `${title}（未关联本地笔记）`, `${title} (no linked local note)`) });
        }
        if (item.summary) detail.createEl("p", { cls: "amh-summary", text: item.summary });
        const key = item.path || item.id;
        const session = this.studios.get(key);
        const studio = this.openStudioKey === key ? session : null;
        const actions = detail.createDiv({ cls: "amh-actions" });
        button(actions, t("复制条目 ID", "Copy item ID"), () => this.copyText(item.id));
        button(actions, studio ? "收起定稿工作台" : proposals ? "✨ 对话改写 / 编辑定稿" : "✨ 编辑并生成待审提案", () => {
            if (studio) {
                this.openStudioKey = null;
                this.render();
            } else {
                this.openStudio(item);
            }
        }).disabled = this.busy;
        if (proposals) {
            const approve = button(actions, "✓ 批准入库", () => this.confirmReview(item, "approve", approve), "amh-button mod-cta");
            approve.disabled = this.busy || !item.approval_target
                || Boolean(session?.loading || session?.busy || session?.dirty || session?.conflict || studio?.editable);
            const reject = button(actions, "✕ 驳回", () => this.confirmReview(item, "reject", reject), "amh-button amh-reject");
            reject.disabled = this.busy;
        }
        button(actions, "📄 查看原文件", () => this.openNote(item.path));
        const related = detail.createDiv({ cls: "amh-pills amh-similar" });
        if (item.similar?.length) {
            related.createEl("span", { cls: "amh-muted", text: t("相似记忆", "Related memories") });
            for (const match of item.similar) button(related, match.title || match.id, () => this.openNote(match.path), "amh-pill");
        }
        if (studio) this.mountStudio(detail, studio);
        return title;
    }

    mountStudio(parent, studio) {
        this.visibleStudio = studio;
        studio.mount(parent);
    }

    openStudio(item, focused = false) {
        if (this.closed) return;
        const key = item.path || item.id;
        if (!this.studios.has(key)) this.studios.set(key, new CoauthorStudio(this, item, key));
        const studio = this.studios.get(key);
        this.tab = "review";
        if (!focused) {
            this.reviewQueues[this.queue].selectedId = item.id;
            this.reviewDetailOpen = true;
        }
        this.openStudioKey = focused ? null : key;
        this.focusedStudioKey = focused ? key : null;
        if (!studio.review && !studio.loading) void studio.load();
        else this.render();
    }

    finishStudio(studio) {
        this.studios.delete(studio.key);
        if (this.openStudioKey === studio.key) this.openStudioKey = null;
        if (this.focusedStudioKey === studio.key) this.focusedStudioKey = null;
    }

    selectNewProposal(id) {
        this.tab = "review";
        this.queue = "proposals";
        this.reviewQueues.proposals = { ...reviewQueueState(), selectedId: id };
        this.reviewDetailOpen = true;
        this.openStudioKey = null;
        this.focusedStudioKey = null;
    }

    confirmReview(item, action, origin) {
        if (this.busy || !proposalKeyAllowed(item)) return;
        new ReviewModal(this.app, item, action, reason => {
            if (action === "approve") {
                return this.reload(this.tab === "health",
                    ["proposals", "approve", item.proposal_key, "--by", "obsidian_ui", "--exact"], this.t("已批准入库", "Proposal approved"));
            }
            return this.reload(true, ["proposals", "reject", item.proposal_key, `--reason=${reason}`, "--exact"], this.t("已驳回提案", "Proposal rejected"));
        }, this.locale, origin).open();
    }

    confirmRecall(item) {
        if (this.busy || !item.stale_warning || !canonicalPath(item.path)
                || !item.path.startsWith("wiki/") || !validId(item.id)) return;
        new ReviewModal(this.app, item, "recall", reason => this.reload(true,
            ["memory", "recall", item.id, `--reason=${reason}`, "--json"], this.t("已撤回记忆", "Memory recalled")), this.locale).open();
    }

    feedbackButtons(parent, item, override = false) {
        if (!feedbackAllowed(item)) return;
        for (const [signal, label, notice] of FEEDBACK) {
            const helpful = signal === "helpful";
            const title = override ? (helpful ? this.t("人工确认有效", "Mark helpful") : this.t("人工标记误导", "Mark misleading")) : label;
            const message = override ? this.t(notice, helpful ? "Helpful verdict recorded" : "Misleading verdict recorded") : notice;
            button(parent, title, () => this.reload(false,
                ["hygiene", "feedback", item.id, "--signal", signal, "--json"], message)).disabled = this.busy;
        }
    }

    renderDebugger(parent) {
        const controls = parent.createDiv({ cls: "amh-debug-fields" });
        const task = controls.createEl("label", { text: "任务", cls: "amh-debug-task" }).createEl("textarea", {
            value: this.debugFields.task, attr: { rows: "3" },
        });
        task.addEventListener("input", () => { this.debugFields.task = task.value; });
        const agent = controls.createEl("label", { text: "Agent" }).createEl("select");
        for (const { id } of this.data.agents) agent.createEl("option", { value: id, text: id });
        if (!this.data.agents.some(({ id }) => id === this.debugFields.agent)) {
            this.debugFields.agent = this.data.agents[0]?.id || "";
        }
        agent.value = this.debugFields.agent;
        agent.addEventListener("change", () => { this.debugFields.agent = agent.value; });
        for (const [key, label, attr] of [
            ["project", "项目（可选）", { type: "text" }],
            ["cwd", "工作目录（可选）", { type: "text" }],
            ["budget", "Token 预算", { type: "number", min: "1", max: "12000", step: "1" }],
        ]) {
            const input = controls.createEl("label", { text: label }).createEl("input", {
                value: this.debugFields[key], attr,
            });
            input.addEventListener("input", () => { this.debugFields[key] = input.value; });
        }
        const delegation = controls.createEl("label", { text: "委托降权模拟" }).createEl("select");
        for (const [value, text] of [["", "无"], ["public", "委托卡: public"],
            ["project-public", "委托卡: project-public"]]) {
            delegation.createEl("option", { value, text });
        }
        delegation.value = this.debugFields.delegation;
        delegation.addEventListener("change", () => { this.debugFields.delegation = delegation.value; });
        button(parent, this.debugBusy ? "正在模拟…" : "▶ 模拟召回", () => this.simulateRecall(),
            "amh-button mod-cta").disabled = this.debugBusy || !agent.value;
        if (this.debugError) parent.createDiv({ cls: "amh-error", text: this.debugError, attr: { role: "alert" } });
        if (this.debugResult?.delegated) {
            const comparison = parent.createDiv({ cls: "amh-comparison" });
            this.renderPack(comparison.createDiv(), this.debugResult.full, "Agent 权限");
            this.renderPack(comparison.createDiv(), this.debugResult.delegated, `委托卡: ${this.debugResult.cap}`);
        } else if (this.debugResult) {
            this.renderPack(parent, this.debugResult.full);
        }
    }

    async simulateRecall() {
        if (this.debugBusy) return;
        const { agent, task, project, cwd, budget, delegation } = this.debugFields;
        this.debugResult = null;
        if (!task.trim() || !Number.isInteger(Number(budget)) || Number(budget) < 1 || Number(budget) > 12000) {
            this.debugError = "请填写任务，并输入 1 到 12000 的整数预算。";
            this.render();
            return;
        }
        this.debugBusy = true;
        this.debugError = "";
        this.render();
        try {
            const args = ["obsidian", "simulate-pack", "--agent", agent, `--task=${task.trim()}`,
                "--budget", String(Number(budget))];
            if (project.trim()) args.push(`--project=${project.trim()}`);
            if (cwd.trim()) args.push(`--cwd=${cwd.trim()}`);
            const full = await this.plugin.cli(...args, "--json");
            const delegated = delegation
                ? await this.plugin.cli(...args, "--delegation-sensitivity", delegation, "--json")
                : null;
            this.debugResult = { full, delegated, cap: delegation };
        } catch (error) {
            this.debugError = error.message;
        } finally {
            this.debugBusy = false;
            if (!this.closed && this.tab === "debugger") this.render();
        }
    }

    renderPack(parent, pack, title = "Context Pack") {
        const { budget_tokens: limit, estimated_tokens: used } = pack;
        parent = panelSection(parent, title);
        const budgetLabel = this.t(`预算单位（估算） ${used} / ${limit}`, `Estimated budget units ${used} / ${limit}`);
        badge(parent, budgetLabel, used >= limit ? "reference" : "project");
        meter(parent, [[ratio(used, limit), used >= limit ? "reference" : "project"]], budgetLabel);
        if (pack.content) button(parent, this.t("复制上下文包", "Copy context pack"), () => this.copyText(pack.content));
        parent.createEl("pre", { cls: "amh-pack", text: pack.content || "预算不足以显示 Context Pack。" });
        const interventions = parent.createDiv({ cls: "amh-pills" });
        for (const [field, label] of Object.entries(FILTERED_LABELS)) {
            if (pack.filtered_summary[field]) badge(interventions, label + " " + pack.filtered_summary[field], "reference");
        }
        const list = parent.createDiv({ cls: "amh-list" });
        for (const item of pack.explanations) {
            const card = list.createEl("article", { cls: "amh-card" });
            card.createEl("h3", { text: item.id });
            card.createDiv({ text: `${item.section} · BM25 ${item.bm25_score ?? "—"}` });
            card.createDiv({ cls: "amh-muted", text: `匹配词 ${item.matched_terms.join(" · ") || "—"}` });
            if (item.warnings.length) badge(card, item.warnings.join(" · "), "reference");
        }
        if (pack.filtered_items.length) {
            parent.createEl("h3", { text: "过滤与降权条目" });
            const filtered = parent.createEl("ul", { cls: "amh-filtered" });
            for (const item of pack.filtered_items) {
                filtered.createEl("li", { text: `${item.id} · ${item.section} · ${item.reason}` });
            }
        }
    }

    renderConflicts(parent) {
        if (!this.data.conflicts.length) empty(parent, "没有待裁决的冲突。");
        for (const group of this.data.conflicts) {
            const section = parent.createEl("section", { cls: "amh-conflict" });
            section.createEl("h2", { text: group.topic_key });
            section.createDiv({ cls: "amh-muted", text: `${group.project || "全局"} · ${group.scope}` });
            const comparison = section.createDiv({ cls: "amh-comparison" });
            const [left, firstRight] = group.items;
            this.renderConflictPeer(comparison.createDiv(), left, group.topic_key);
            const rightColumn = comparison.createDiv();
            let right = firstRight;
            if (group.items.length > 2) {
                const select = rightColumn.createEl("label", { text: "右侧比较对象" }).createEl("select");
                for (const item of group.items.slice(1)) {
                    select.createEl("option", { value: item.id, text: item.title });
                }
                select.addEventListener("change", () => {
                    right = group.items.find(item => item.id === select.value);
                    preview.empty();
                    this.renderConflictPeer(preview, right, group.topic_key);
                });
            }
            const preview = rightColumn.createDiv();
            this.renderConflictPeer(preview, right, group.topic_key);
            const actions = section.createDiv({ cls: "amh-actions" });
            const confirm = item => new ConflictModal(this.app, group, item,
                options => this.resolveConflict(group, options)).open();
            button(actions, "保留左侧", () => confirm(left)).disabled = this.busy;
            button(actions, "保留右侧", () => confirm(right)).disabled = this.busy;
            const merge = group.items.length === 2 ? "合并两条" : `合并全部 ${group.items.length} 条`;
            button(actions, merge, () => confirm(null)).disabled = this.busy;
        }
    }

    renderConflictPeer(parent, item, topic) {
        const card = parent.createEl("article", { cls: "amh-card amh-peer" });
        button(card, item.title, () => this.openNote(item.path), "amh-link");
        const labels = card.createDiv({ cls: "amh-pills" });
        badge(labels, item.authority_level, "reference");
        badge(labels, topic);
        if (item.updated_at) card.createDiv({ cls: "amh-muted", text: item.updated_at });
        if (item.summary) card.createEl("p", { text: item.summary });
        if (item.body_preview) card.createEl("pre", { text: item.body_preview });
    }

    async resolveConflict(group, options) {
        const result = await this.reload(false, [
            "conflicts", "resolve", group.topic_key, ...options,
            `--project=${group.project || ""}`, `--scope=${group.scope}`, "--json",
        ]);
        if (result?.proposal_id) {
            new Notice(`已生成待审提案 ${result.proposal_id}`);
            if (!this.closed) {
                this.reviewQueues.proposals.filters = noteFilters();
                this.reviewQueues.proposals.listScroll = 0;
                this.changeTab("review", "proposals");
            }
        }
    }

    renderExposure(parent) {
        const agents = this.data.agents;
        if (!agents.length) {
            empty(parent, "权限策略中没有 Agent。");
            return;
        }
        if (!agents.some(agent => agent.id === this.agent)) this.agent = agents[0].id;
        const accessBuckets = result => Object.keys(ACCESS).map(key => [
            ACCESS[key].badge, result[key + "_count"], key,
        ]);
        const grid = parent.createDiv({ cls: "amh-agents" });
        for (const agent of agents) {
            const card = selectButton(grid, "", agent.id === this.agent, () => {
                this.agent = agent.id;
                this.render();
            }, "amh-agent");
            card.createEl("span", { cls: "amh-agent-name", text: agent.id });
            card.createEl("span", { cls: "amh-muted", text: agent.role || "" });
            const labels = card.createEl("span", { cls: "amh-pills" });
            badge(labels, agent.max_sensitivity || "—", LEVEL_COLORS[agent.max_sensitivity]);
            badge(labels, agent.write_mode || "—");
            const policy = this.data.exposure_by_agent[agent.id];
            const buckets = accessBuckets(policy);
            meter(card, buckets.map(([, count, tone]) => [ratio(count, policy.items.length), tone]),
                buckets.map(([label, count]) => label + " " + count).join(" · "));
        }

        const result = this.data.exposure_by_agent[this.agent];
        const filters = parent.createDiv({ cls: "amh-controls" });
        this.pills(filters, [["", "全部 · " + result.items.length], ...Object.entries(ACCESS).map(([key, labels]) =>
            [key, labels.filter + " · " + result[key + "_count"]])],
            this.access, access => {
                this.access = access;
                this.render();
            });
        const list = parent.createDiv({ cls: "amh-list" });
        const visible = result.items.filter(item => !this.access || item.access === this.access);
        for (const item of visible) {
            const row = button(list, "", () => this.openNote(item.path), "amh-row");
            row.createEl("span", { cls: "amh-row-title", text: item.title });
            const labels = this.noteBadges(row, item);
            badge(labels, ACCESS[item.access].badge, item.access);
        }
        if (!visible.length) empty(list, "没有符合该权限筛选的记忆。");
    }

    renderActive(parent) {
        this.filterNotes(parent, this.data.active_memories, this.activeFilters, (list, notes) => {
            for (const item of notes) {
                const card = list.createEl("article", { cls: "amh-card amh-active-card" });
                const team = item.layer === "team";
                const row = team ? card.createDiv({ cls: "amh-row amh-team-row" })
                    : button(card, "", () => this.openNote(item.path), "amh-row");
                row.createEl("span", { cls: "amh-row-title", text: item.title });
                const labels = this.noteBadges(row, item);
                badge(labels, team ? "team · 只读" : "personal", team ? "project" : "");
                if (team) {
                    badge(labels, item.path);
                    if (item.topic_key) badge(labels, item.topic_key);
                    continue;
                }
                if (item.pack_id) badge(labels, `pack:${item.pack_id}`);
                badge(labels, `召回 ${item.recall_count ?? 0} 次`);
                if (item.topic_key) badge(labels, item.topic_key);
                if (item.stale_warning) {
                    badge(labels, `超期 · ${item.stale_warning.days_since} 天（阈值 ${item.stale_warning.threshold_days} 天）`, "deny");
                }
                if (item.anchor_missing?.length) badge(labels, "锚点缺失", "deny");
                if (item.invalid_anchors?.length) badge(labels, "锚点无效", "deny");
                if (item.feedback_warning || (item.feedback?.effective_score == null && item.feedback?.misleading >= 2)) {
                    badge(labels, "多次误导已降权", "deny");
                }
                const anchorIssues = [
                    ["缺失锚点", item.anchor_missing || []], ["无效锚点", item.invalid_anchors || []],
                ];
                for (const [label, paths] of anchorIssues) {
                    if (!paths.length) continue;
                    const detail = card.createEl("ul", { cls: "amh-anchor-paths", attr: { "aria-label": label } });
                    for (const anchor of paths) detail.createEl("li").createEl("code", { text: anchor || "（空路径）" });
                }
                const { helpful = 0, misleading = 0 } = item.feedback || {};
                const actions = card.createDiv({ cls: "amh-actions" });
                if (this.data.lineage.nodes?.[item.path]) {
                    button(actions, this.t("查看血缘", "View lineage"), () => {
                        this.lineageFocus = item.path;
                        this.changeTab("lineage");
                    });
                }
                if (item.path.startsWith("wiki/")) {
                    button(actions, "✨ 对话改写提案", () => this.openStudio(item, true)).disabled = this.busy;
                }
                actions.createEl("span", { cls: "amh-muted", text: `有用 ${helpful} · 误导 ${misleading}` });
                this.feedbackButtons(actions, item);
            }
        }, { withHygiene: true });
    }

    renderTimeline(parent) {
        const actions = parent.createDiv({ cls: "amh-actions" });
        button(actions, "🗺️ 打开血缘画布 Lineage.canvas", () => this.openNote(LINEAGE_CANVAS));
        this.graphButton(actions, "🕸️ 打开全景关系图谱");
        const events = this.data.timeline;
        const projects = [...new Set(events.map(event => event.project).filter(Boolean))].sort();
        const select = parent.createEl("select", { cls: "amh-timeline-project", attr: { "aria-label": "时间线项目" } });
        select.createEl("option", { value: "", text: "全部项目" });
        for (const project of projects) select.createEl("option", { value: project, text: project });
        if (!projects.includes(this.timelineProject)) this.timelineProject = "";
        select.value = this.timelineProject;
        select.addEventListener("change", () => {
            this.timelineProject = select.value;
            this.render();
        });
        const visible = events.filter(event => !this.timelineProject || event.project === this.timelineProject);
        if (!visible.length) empty(parent, "暂无时间线事件。");
        const types = parent.createDiv({ cls: "amh-pills" });
        for (const [kind, count] of distribution(visible, "kind")) {
            badge(types, (TIMELINE_LABELS[kind] || kind) + " · " + count, "project");
        }
        const feed = parent.createDiv({ cls: "amh-list" });
        for (const event of visible) {
            const row = feed.createEl("article", { cls: "amh-card amh-timeline-event" });
            row.dataset.tone = ({ recalled: "deny", rejected: "deny", approved: "allow", feedback: "capture" })[event.kind] || "project";
            const meta = row.createDiv({ cls: "amh-pills" });
            badge(meta, TIMELINE_LABELS[event.kind] || event.kind);
            meta.createEl("time", { cls: "amh-muted", text: event.timestamp, attr: { datetime: event.timestamp } });
            if (event.project) badge(meta, event.project);
            button(row, event.title || event.id, () => this.openNote(event.path), "amh-link");
            if (event.detail) row.createDiv({ cls: "amh-muted", text: event.detail });
        }
    }

    renderLineage(parent) {
        const t = this.t;
        const { nodes = {}, edges = [] } = this.data.lineage;
        const graph = lineageAdjacency(edges);
        const keys = Object.keys(nodes).sort((a, b) => nodes[a].title.localeCompare(nodes[b].title, this.locale) || a.localeCompare(b));
        const controls = parent.createDiv({ cls: "amh-lineage-controls amh-instrument" });
        const actions = controls.createDiv({ cls: "amh-actions" });
        button(actions, t("打开血缘画布", "Open lineage canvas"), () => this.openNote(LINEAGE_CANVAS));
        this.graphButton(actions, t("打开全景图谱", "Open vault graph"));
        if (!keys.length) {
            empty(parent, t("暂无可浏览的血缘节点。", "No lineage nodes are available."));
            return;
        }
        if (!nodes[this.lineageFocus]) {
            const preferred = ["archive", "refine", "supersede"].map(kind => edges.find(edge => edge.kind === kind)?.to);
            const candidates = [...new Set([...preferred, ...edges.map(edge => edge.to), keys[0]])].filter(key => nodes[key]);
            this.lineageFocus = nodes[this.plugin.activeNotePath] ? this.plugin.activeNotePath
                : candidates.find(key => [...lineageDistances(graph.both, key, 2).values()].includes(2)) || candidates[0];
        }
        const fields = controls.createDiv({ cls: "amh-fields" });
        const search = fields.createEl("input", { attr: {
            type: "search", placeholder: t("搜索血缘节点", "Search lineage nodes"), "aria-label": t("搜索血缘节点", "Search lineage nodes"),
        } });
        const focus = fields.createEl("select", { attr: { "aria-label": t("血缘焦点", "Lineage focus") } });
        const depths = controls.createDiv({ cls: "amh-pills" });
        const depthButtons = new Map();
        const chart = parent.createDiv({ attr: { "aria-label": t("血缘多跳图", "Multi-hop lineage") } });
        const fillChoices = () => {
            const query = search.value.trim().toLocaleLowerCase();
            focus.empty();
            for (const key of keys) {
                const node = nodes[key];
                if (key !== this.lineageFocus && ![node.title, key].some(value => value.toLocaleLowerCase().includes(query))) continue;
                const [layer] = lineageLayer(node, t);
                focus.createEl("option", { value: key, text: layer + " · " + node.title });
            }
            focus.value = this.lineageFocus;
        };
        const jump = (key, moveFocus = false) => {
            this.lineageFocus = key;
            if (moveFocus) search.value = "";
            fillChoices();
            draw();
            if (moveFocus) focus.focus({ preventScroll: true });
        };
        const draw = () => {
            chart.empty();
            for (const [depth, control] of depthButtons) {
                control.setAttribute("aria-pressed", String(depth === this.lineageDepth));
            }
            const anchor = this.lineageFocus;
            const upstream = lineageDistances(graph.up, anchor, this.lineageDepth);
            const downstream = lineageDistances(graph.down, anchor, this.lineageDepth);
            const connected = lineageDistances(graph.both, anchor, Infinity);
            const neighbors = new Set([...connected].filter(([, distance]) => distance <= this.lineageDepth).map(([key]) => key));
            const visible = edges.filter(edge => neighbors.has(edge.from) && neighbors.has(edge.to));
            const furthest = [...connected.values()].reduce((maximum, distance) => Math.max(maximum, distance), 0);
            chart.createDiv({ cls: "amh-lineage-count amh-muted", attr: { role: "status" },
                text: t(`${neighbors.size} 个节点 · ${visible.length} 条关系 · 本链最远 ${furthest} 跳`,
                    `${neighbors.size} nodes · ${visible.length} relations · max ${furthest} hops`) });
            const links = new Map([...neighbors].map(key => [key, []]));
            for (const edge of visible) {
                // Show each arrow on its downstream card, or on its upstream card when it points toward the focus.
                const location = edge.to === anchor || (upstream.has(edge.from) && upstream.has(edge.to)) ? edge.from : edge.to;
                links.get(location).push(edge);
            }
            const lanes = chart.createDiv({ cls: "amh-lineage-lanes" });
            const order = (entries, direction) => entries.sort((a, b) =>
                direction * (a[1] - b[1]) || nodes[a[0]].title.localeCompare(nodes[b[0]].title, this.locale));
            const before = order([...upstream].filter(([key]) => key !== anchor &&
                (!downstream.has(key) || upstream.get(key) <= downstream.get(key))), -1);
            const after = order([...downstream].filter(([key]) => key !== anchor &&
                (!upstream.has(key) || downstream.get(key) < upstream.get(key))), 1);
            const branches = order([...connected].filter(([key]) => neighbors.has(key) &&
                !upstream.has(key) && !downstream.has(key)), 1);
            for (const [name, list, direction] of [
                [t("上游", "Upstream"), before, "-"],
                [t("当前焦点", "Focus"), [[anchor, 0]], ""],
                [t("下游", "Downstream"), after, "+"],
                ...(branches.length ? [[t("关联分支", "Related branches"), branches, ""]] : []),
            ]) {
                const lane = panelSection(lanes, name, "amh-lineage-lane");
                if (!list.length) empty(lane, t("此方向无已记录的关系", "No recorded relations in this direction"));
                const showCards = (container, entries) => {
                    for (const [key, distance] of entries) {
                        this.renderLineageNode(container, nodes, key, links.get(key),
                            distance ? direction + distance + t(" 跳", " hops") : t("当前焦点", "Focus"), jump, key === anchor);
                    }
                };
                showCards(lane, list.slice(0, 8));
                if (list.length > 8) {
                    const more = lane.createEl("details", { cls: "amh-bars-more" });
                    more.createEl("summary", { text: t(`展开其余 ${list.length - 8} 个节点`, `Show ${list.length - 8} more nodes`) });
                    showCards(more, list.slice(8));
                }
            }
        };
        for (const depth of [1, 2, 3, Infinity]) {
            const label = depth === Infinity ? t("全链路", "Full chain") : t(`${depth} 跳`, `${depth} hops`);
            depthButtons.set(depth, selectButton(depths, label, this.lineageDepth === depth, () => {
                this.lineageDepth = depth;
                draw();
            }));
        }
        search.addEventListener("input", fillChoices);
        focus.addEventListener("change", () => jump(focus.value));
        fillChoices();
        draw();
    }

    renderLineageNode(parent, nodes, key, relations, hop, jump, isFocus) {
        const t = this.t;
        const node = nodes[key];
        const [layer, tone] = lineageLayer(node, t);
        const card = parent.createEl("article", { cls: "amh-lineage-card" });
        card.dataset.tone = tone;
        const badges = card.createDiv({ cls: "amh-pills" });
        badge(badges, layer, tone);
        badge(badges, hop);
        if (node.type && node.type !== node.layer) badge(badges, node.type);
        const heading = card.createEl("h3");
        if (node.path) button(heading, node.title, () => this.openNote(node.path), "amh-evidence-link");
        else heading.createEl("span", { text: node.title });
        const excerpt = card.createEl("p", { cls: "amh-lineage-excerpt",
            text: node.summary || t("原笔记暂无可提取的正文。", "No text excerpt is available."),
            attr: node.summary ? { title: node.summary } : {} });
        if (!node.path) excerpt.classList.toggle("is-snapshot", true);
        for (const edge of relations) {
            const row = card.createDiv({ cls: "amh-lineage-relation" });
            const incoming = edge.to === key;
            const other = incoming ? edge.from : edge.to;
            badge(row, incoming ? "← " + t(edge.label, edge.label_en) : t(edge.label, edge.label_en) + " →", tone);
            button(row, nodes[other].title, () => jump(other, true), "amh-evidence-link");
        }
        const actions = card.createDiv({ cls: "amh-actions" });
        if (!isFocus) button(actions, t("设为焦点", "Set focus"), () => jump(key, true));
        if (!node.path && node.archive_path) {
            button(actions, t("打开归档记忆", "Open archived memory"), () => this.openNote(node.archive_path));
        }
    }
}

class InspectorView extends ItemView {
    constructor(leaf, plugin) {
        super(leaf);
        this.plugin = plugin;
        this.request = 0;
    }

    getViewType() { return VIEW_TYPE_INSPECTOR; }
    getDisplayText() { return "笔记记忆透视"; }
    getIcon() { return "scan-search"; }

    async onOpen() {
        this.contentEl.addClass("amh-view");
        this.root = this.contentEl.createDiv({ cls: "amh-console amh-inspector" });
        void this.show(this.plugin.activeNotePath);
    }

    async onClose() {
        this.request++;
        this.root = null;
        this.contentEl.empty();
    }

    async show(notePath) {
        if (!this.root) return;
        const request = ++this.request;
        const root = this.root;
        root.empty();
        if (!notePath) {
            empty(root, "打开一份 Markdown 笔记查看记忆透视。");
            return;
        }
        const status = root.createDiv({ cls: "amh-muted", text: "正在读取 " + notePath, attr: { role: "status" } });
        try {
            const item = await this.plugin.inspectNote(notePath);
            if (request !== this.request) return;
            root.empty();
            if (item.found) this.renderNote(root, item);
            else empty(root, "这份笔记没有记忆索引记录。");
        } catch (error) {
            if (request === this.request) status.setText(error.message);
        }
    }

    renderNote(root, item) {
        root.createEl("h2", { text: item.title });
        root.createDiv({ cls: "amh-muted", text: [item.path, item.status, item.project].filter(Boolean).join(" · ") });
        const labels = root.createDiv({ cls: "amh-pills" });
        badge(labels, item.sensitivity, LEVEL_COLORS[item.sensitivity]);
        badge(labels, item.type);
        if (item.topic_key) badge(labels, item.topic_key);
        button(root, "✨ 在工作台中对话改写", () => this.plugin.runCommand(async () => {
            const leaf = await this.plugin.activateView();
            leaf.view.openStudio(item, true);
        }));
        root.createEl("h3", { text: "Agent 可见性" });
        for (const { agent, role, access } of item.agent_visibility) {
            const row = root.createDiv({ cls: "amh-inspector-agent" });
            row.createEl("strong", { text: agent });
            badge(row, `${access} · ${ACCESS[access].badge}`, access);
            if (role) row.createDiv({ cls: "amh-muted", text: role });
        }

        root.createEl("h3", { text: "召回与反馈" });
        root.createDiv({ text: `召回 ${item.recall_count} 次 · 最近 ${item.last_recalled_at || "—"}` });
        root.createDiv({ text: `有用 ${item.feedback.helpful} · 误导 ${item.feedback.misleading}` });
        if (item.status === "active" && feedbackAllowed(item)) {
            const actions = root.createDiv({ cls: "amh-actions" });
            for (const [signal, label] of FEEDBACK) {
                const control = button(actions, label, async () => {
                    if (control.disabled) return;
                    control.disabled = true;
                    try {
                        await this.plugin.runCommand(() => this.plugin.recordFeedback(item, signal, item.path));
                    } finally {
                        control.disabled = false;
                    }
                });
            }
        }
        root.createEl("h3", { text: "锚点" });
        if (!item.anchor_missing.length && !item.anchor_invalid.length) root.createDiv({ text: "无锚点异常" });
        for (const [label, paths] of [["缺失", item.anchor_missing], ["无效", item.anchor_invalid]]) {
            for (const anchor of paths) badge(root, `${label} · ${anchor || "（空路径）"}`, "deny");
        }

        if (item.topic_key) {
            root.createEl("h3", { text: "主题冲突" });
            if (!item.conflict_with.length) root.createDiv({ text: "无待裁决的同级条目" });
            for (const peer of item.conflict_with) this.noteLink(root, peer);
        }
        const { supersedes, superseded_by: successors, source_path: source } = item.lineage;
        if (supersedes.length || successors.length || source) {
            root.createEl("h3", { text: "记忆血缘" });
            for (const [label, links] of [["替代了", supersedes], ["被替代为", successors]]) {
                for (const note of links) this.noteLink(root, note, label);
            }
            if (source) this.noteLink(root, { title: source, path: source }, "证据");
        }
    }

    noteLink(parent, item, label) {
        const row = parent.createDiv();
        button(row, label ? `${label} · ${item.title}` : item.title, () => this.plugin.openNote(item.path), "amh-link");
    }
}

module.exports = class AgentMemoryHubPlugin extends Plugin {
    get uiLocale() {
        return (this.locale ?? this.language) === "en" ? "en" : "zh";
    }

    async onload() {
        this.registerView(VIEW_TYPE, leaf => new GovernanceView(leaf, this));
        this.registerView(VIEW_TYPE_INSPECTOR, leaf => new InspectorView(leaf, this));
        const open = () => this.activateView().catch(error => new Notice("无法打开治理台：" + error.message));
        this.addRibbonIcon("shield", "打开 Agent Memory Hub 可视化治理台", open);
        this.addCommand({ id: "open-governance-console", name: "打开可视化治理台", callback: open });
        this.addCommand({ id: "open-health-maintenance", name: localizer(this.uiLocale)("健康与维护", "Open Health & Maintenance"),
            callback: () => this.runCommand(async () => {
                const leaf = await this.activateView();
                leaf.view.changeTab("health");
            }) });
        this.addCommand({ id: "open-inspector-sidebar", name: "打开当前笔记透视侧栏",
            callback: () => this.runCommand(() => this.openInspector()) });
        this.addCommand({ id: "approve-active-proposal", name: "批准当前打开的提案笔记",
            callback: () => this.runCommand(() => this.approveActiveProposal()) });
        this.addCommand({ id: "flag-active-memory-misleading", name: "标记当前打开记忆为误导",
            callback: () => this.runCommand(() => this.flagActiveMemory("misleading")) });
        this.addCommand({ id: "flag-active-memory-helpful", name: "标记当前打开记忆为有用",
            callback: () => this.runCommand(() => this.flagActiveMemory("helpful")) });
        const { workspace } = this.app;
        this.activeNotePath = this.currentMarkdownPath();
        this.registerEvent(workspace.on("active-leaf-change", leaf => this.inspectActiveLeaf(leaf)));
        this.registerEvent(workspace.on("file-open", file => {
            if (file) return this.inspectFile(file);
        }));
        const statusEl = this.addStatusBarItem();
        this.statusButton = button(statusEl, "🛡️ AMH: 正在读取…", async () => {
            const leaf = await open();
            if (this.reviewInbox?.highRisk) leaf?.view.openReviewInbox(this.reviewInbox);
        }, "amh-status");
        this.registerObsidianProtocolHandler("agent-memory-hub", async params => {
            const leaf = await open();
            if (leaf && params.graph === "1") await this.openGraph(leaf);
        });
        workspace.onLayoutReady(() => {
            const leaf = workspace.getLeavesOfType(VIEW_TYPE)[0];
            if (!leaf) void open();
            else if (!(leaf.view instanceof GovernanceView)) void this.runCommand(() => this.loadGovernanceData());
        });
    }

    async loadGovernanceData() {
        try {
            const data = await this.cli("obsidian", "data");
            this.reviewInbox = inboxBrief(data, this.uiLocale);
            this.statusButton.setText(`🛡️ AMH · ${this.reviewInbox.headline}`);
            return data;
        } catch (error) {
            this.reviewInbox = null;
            this.statusButton.setText(localizer(this.uiLocale)("🛡️ AMH · 数据不可用", "🛡️ AMH · Data unavailable"));
            throw error;
        }
    }

    async runCommand(action) {
        try {
            return await action();
        } catch (error) {
            new Notice("Agent Memory Hub：" + error.message);
        }
    }

    markdownPath(file) {
        const notePath = file?.path;
        return notePath && /\.md$/i.test(notePath) && this.app.vault.getAbstractFileByPath(notePath) ? notePath : null;
    }

    currentMarkdownPath() {
        return this.markdownPath(this.app.workspace.getActiveViewOfType(MarkdownView)?.file);
    }

    inspectNote(notePath) {
        return notePath.startsWith("-")
            ? this.cli("obsidian", "inspect", "--json", "--", notePath)
            : this.cli("obsidian", "inspect", notePath, "--json");
    }

    inspectActiveLeaf(leaf) {
        if (leaf?.view?.file) return this.inspectFile(leaf.view.file);
    }

    inspectFile(file, force = false) {
        const notePath = this.markdownPath(file);
        if (!force && this.activeNotePath === notePath) return;
        this.activeNotePath = notePath;
        const governance = this.app.workspace.getLeavesOfType(VIEW_TYPE)[0]?.view;
        if (governance instanceof GovernanceView && governance.tab === "health" && !governance.busy && !governance.closed) {
            governance.render();
        }
        return Promise.all(this.app.workspace.getLeavesOfType(VIEW_TYPE_INSPECTOR)
            .filter(leaf => leaf.view instanceof InspectorView)
            .map(leaf => leaf.view.show(notePath)));
    }

    async openInspector() {
        const { workspace } = this.app;
        const current = workspace.getActiveViewOfType(MarkdownView)?.file;
        if (current) this.inspectFile(current);
        const existing = workspace.getLeavesOfType(VIEW_TYPE_INSPECTOR)[0];
        const leaf = existing || workspace.getRightLeaf(false);
        if (!leaf) throw new Error("无法创建笔记透视侧栏。");
        if (!existing) await leaf.setViewState({ type: VIEW_TYPE_INSPECTOR, active: true });
        await workspace.revealLeaf(leaf);
    }

    async approveActiveProposal() {
        const notePath = this.currentMarkdownPath();
        if (!notePath || !/^inbox\/proposals\/[^/]+\.md$/i.test(notePath)) {
            new Notice("请先打开待审提案笔记。");
            return;
        }
        const item = await this.inspectNote(notePath);
        if (!item.found || item.status !== "proposed" || item.path !== notePath || !proposalKeyAllowed(item) || !item.approval_target) {
            new Notice("当前笔记没有可批准的待审提案。");
            return;
        }
        new ReviewModal(this.app, item, "approve", () => this.runCommand(async () => {
            await this.cli("proposals", "approve", item.proposal_key, "--by", "obsidian_ui", "--exact");
            new Notice("已批准入库");
            await this.refreshGovernance();
        }), this.uiLocale).open();
    }

    async flagActiveMemory(signal) {
        const notePath = this.currentMarkdownPath();
        if (!canonicalPath(notePath)) {
            new Notice("请先打开正式记忆笔记。");
            return;
        }
        const item = await this.inspectNote(notePath);
        if (!item.found || item.status !== "active" || item.path !== notePath || !feedbackAllowed(item)) {
            new Notice("当前笔记没有正式记忆。");
            return;
        }
        await this.recordFeedback(item, signal, notePath);
    }

    async recordFeedback(item, signal, notePath) {
        const feedback = FEEDBACK.find(([value]) => value === signal);
        if (!feedback || !feedbackAllowed(item)) return;
        await this.cli("hygiene", "feedback", item.id, "--signal", signal, "--json");
        new Notice(feedback[2]);
        if (this.activeNotePath === notePath) await this.inspectFile({ path: notePath }, true);
        await this.refreshGovernance();
    }

    async refreshGovernance() {
        const view = this.app.workspace.getLeavesOfType(VIEW_TYPE)[0]?.view;
        if (!(view instanceof GovernanceView)) await this.loadGovernanceData();
        else if (view.busy) view.refreshPending = true;
        else await view.reload(false);
    }

    openNote(notePath, consoleLeaf) {
        if (!notePath) return;
        if (!this.app.vault.getAbstractFileByPath(notePath)) {
            new Notice("未找到文件：" + notePath);
            return;
        }
        const workspace = this.app.workspace;
        if (consoleLeaf) workspace.setActiveLeaf(consoleLeaf);
        void workspace.openLinkText(notePath, "", consoleLeaf ? "split" : "tab").catch(error => {
            new Notice("无法打开文件：" + error.message);
        });
    }

    cli(...args) {
        const basePath = this.app.vault.adapter.getBasePath();
        return runCli(basePath, args);
    }

    cliWithInput(args, stdinText) {
        return runCli(this.app.vault.adapter.getBasePath(), args, stdinText);
    }

    async activateView() {
        if (this.openingView) return this.openingView;
        const workspace = this.app.workspace;
        this.openingView = (async () => {
            const existing = workspace.getLeavesOfType(VIEW_TYPE)[0];
            const leaf = existing || workspace.getLeaf("tab");
            if (!existing) await leaf.setViewState({ type: VIEW_TYPE, active: true });
            await workspace.revealLeaf(leaf);
            return leaf;
        })();
        try {
            return await this.openingView;
        } finally {
            this.openingView = null;
        }
    }

    async openGraph(consoleLeaf) {
        if (this.openingGraph) return;
        this.openingGraph = true;
        try {
            const workspace = this.app.workspace;
            if (this.graphLeaf && workspace.getLeavesOfType("graph").includes(this.graphLeaf)) {
                await workspace.revealLeaf(this.graphLeaf);
                return;
            }
            workspace.setActiveLeaf(consoleLeaf);
            const split = workspace.getLeaf("split", "vertical");
            workspace.setActiveLeaf(split);
            this.app.commands.executeCommandById("graph:open");
            if (split.getViewState().type !== "graph") {
                await split.setViewState({ type: "graph", active: true });
            }
            this.graphLeaf = split;
            await workspace.revealLeaf(split);
        } catch (error) {
            new Notice("无法打开关系图谱：" + error.message);
        } finally {
            this.openingGraph = false;
        }
    }
};
