const { Plugin, ItemView, Modal, Notice } = require("obsidian");
const { execFile } = require("child_process");
const { accessSync, constants } = require("fs");
const path = require("path");

const VIEW_TYPE = "agent-memory-hub-console";
const VIEW_TITLE = "Agent Memory Hub 治理台";
const DASHBOARD = "obsidian/Dashboard.md";
const SENSITIVITIES = ["local-private", "project-public", "public"];
const LEVEL_COLORS = {
    public: "public",
    "project-public": "project",
    "local-private": "private",
    confidential: "confidential",
    secret: "secret",
};
const ACCESS = {
    allow: { badge: "全文可见", count: "允许全文", filter: "全文可见" },
    reference: { badge: "引用级保护", count: "仅引用脱敏", filter: "仅引用保护" },
    deny: { badge: "已拦截隐身", count: "物理拦截隐身", filter: "物理拦截" },
};
const TABS = [
    ["review", "📥 待审审批台"],
    ["exposure", "🛡️ Agent 暴露面模拟器"],
    ["active", "📚 正式记忆巡检"],
    ["lineage", "🧬 记忆血缘与演进"],
];

function cliError(error, stdout, stderr) {
    try {
        const result = JSON.parse(stdout);
        if (result.error) return result.message || result.error;
    } catch {
        // The CLI can also report errors on stderr.
    }
    return stderr.trim().split("\n").pop() || error.message;
}

function runCli(basePath, args) {
    let python = "python3";
    try {
        accessSync("/usr/bin/python3", constants.X_OK);
        python = "/usr/bin/python3";
    } catch {
        // Fall back to the augmented PATH on other desktop installations.
    }
    return new Promise((resolve, reject) => {
        execFile(python, [path.join(basePath, "bin", "agent-memory-cli"), ...args], {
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
                resolve(JSON.parse(stdout));
            } catch {
                reject(new Error("CLI 未返回有效的 JSON。"));
            }
        });
    });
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
    return { search: "", project: "", sensitivity: "", hygiene: "" };
}

class ReviewModal extends Modal {
    constructor(app, item, action, submit) {
        super(app);
        this.item = item;
        this.action = action;
        this.submit = submit;
    }

    onOpen() {
        const { contentEl, item } = this;
        const approve = this.action === "approve";
        this.setTitle(approve ? "批准提案入库" : "驳回提案");
        contentEl.addClass("amh-review-modal");
        contentEl.createEl("p", { cls: "amh-modal-title", text: item.title });
        contentEl.createEl("code", { text: item.id });

        let reason;
        if (approve) {
            const destination = contentEl.createEl("p", { text: "入库路径 " });
            destination.createEl("code", { text: item.approval_target });
        } else {
            const label = contentEl.createEl("label", { text: "驳回原因" });
            reason = label.createEl("textarea", { attr: { rows: "3", required: "" } });
            reason.addEventListener("input", () => reason.setCustomValidity(""));
        }

        const actions = contentEl.createDiv({ cls: "amh-actions" });
        button(actions, "取消", () => this.close());
        const confirm = button(actions, approve ? "确认批准" : "确认驳回", () => {
            if (reason && !reason.value.trim()) {
                reason.setCustomValidity("请输入驳回原因。");
                reason.reportValidity();
                reason.focus();
                return;
            }
            confirm.disabled = true;
            this.close();
            void this.submit(reason?.value.trim());
        }, "amh-button mod-cta");
        // Giving focus to Cancel keeps opening the approval dialog separate
        // from confirming it with a second explicit action.
        (reason || actions.firstElementChild).focus();
    }

    onClose() {
        this.contentEl.empty();
    }
}

class BatchApprovalModal extends Modal {
    constructor(app, ids, submit) {
        super(app);
        this.ids = ids;
        this.submit = submit;
    }

    onOpen() {
        this.setTitle("批量批准 L1");
        const { contentEl } = this;
        contentEl.addClass("amh-review-modal");
        contentEl.createEl("p", { text: `当前有 ${this.ids.length} 条 L1 提案` });
        const list = contentEl.createEl("ul", { cls: "amh-batch-ids" });
        for (const id of this.ids) list.createEl("li").createEl("code", { text: id });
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

class GovernanceView extends ItemView {
    constructor(leaf, plugin) {
        super(leaf);
        this.plugin = plugin;
        this.tab = "review";
        this.queue = "proposals";
        this.reviewFilters = noteFilters();
        this.activeFilters = noteFilters();
        this.agent = "codex";
        this.access = "";
        this.data = null;
        this.error = "";
        this.busy = false;
        this.closed = false;
    }

    getViewType() { return VIEW_TYPE; }
    getDisplayText() { return VIEW_TITLE; }
    getIcon() { return "shield"; }

    async onOpen() {
        this.closed = false;
        this.contentEl.addClass("amh-view");
        this.root = this.contentEl.createDiv({ cls: "amh-console" });
        void this.reload(false);
    }

    async onClose() {
        this.closed = true;
        this.contentEl.empty();
    }

    async reload(sync, actionArgs, successMessage) {
        if (this.busy || this.closed) return;
        this.busy = true;
        this.error = "";
        this.render();
        try {
            if (actionArgs) {
                await this.plugin.cli(...actionArgs);
                new Notice(successMessage);
            }
            if (sync) await this.plugin.cli("obsidian", "sync");
            this.data = await this.plugin.cli("obsidian", "data");
        } catch (error) {
            this.error = error.message;
            new Notice("治理台：" + error.message);
        } finally {
            this.busy = false;
            if (!this.closed) this.render();
        }
    }

    openNote(notePath) {
        if (!notePath) return;
        if (!this.app.vault.getAbstractFileByPath(notePath)) {
            new Notice("未找到文件：" + notePath);
            return;
        }
        this.app.workspace.setActiveLeaf(this.leaf);
        void this.app.workspace.openLinkText(notePath, "", "split").catch(error => {
            new Notice("无法打开文件：" + error.message);
        });
    }

    graphButton(parent, label) {
        button(parent, label, () => this.plugin.openGraph(this.leaf));
    }

    changeTab(tab, queue, hygiene) {
        this.tab = tab;
        if (queue) this.queue = queue;
        if (hygiene !== undefined) this.activeFilters.hygiene = hygiene;
        this.render();
    }

    render() {
        const { root, data } = this;
        root.empty();
        const emergency = data?.emergency;
        if (emergency?.mode && emergency.mode !== "normal") {
            const banner = root.createDiv({ cls: "amh-emergency", attr: { role: "alert" } });
            banner.dataset.tone = emergency.mode === "shutdown" ? "deny" : "reference";
            banner.createEl("strong", {
                text: emergency.mode === "shutdown" ? "紧急停用 · shutdown" : "紧急限制 · restricted",
            });
            if (emergency.reason) banner.createDiv({ text: emergency.reason });
        }
        const header = root.createDiv({ cls: "amh-header" });
        header.createEl("h1", { text: "Agent Memory Hub · 可视化治理中心" });
        const subtitle = this.busy ? "正在读取本地治理数据…" : data
            ? `Vault ${data.vault_status.views_synced ? "已生成总览" : "待同步"} · ${new Date(data.generated_at).toLocaleString()}`
            : "本地治理数据暂不可用";
        header.createDiv({ cls: "amh-muted", text: subtitle, attr: { role: "status" } });
        const actions = header.createDiv({ cls: "amh-actions" });
        button(actions, "🔄 刷新数据", () => this.reload(true), "amh-button mod-cta").disabled = this.busy;
        this.graphButton(actions, "🕸️ 打开 6 色关系图谱");
        button(actions, "📋 打开 Markdown 总览", () => this.openNote(DASHBOARD));
        if (this.error) root.createDiv({ cls: "amh-error", text: this.error, attr: { role: "alert" } });
        if (!data) return;

        this.renderCounts(root, data.counts);
        const tabs = root.createEl("nav", { cls: "amh-tabs", attr: { "aria-label": "治理台页面" } });
        for (const [tab, label] of TABS) {
            selectButton(tabs, label, tab === this.tab, () => this.changeTab(tab), "amh-tab");
        }
        const panel = root.createDiv({ cls: "amh-panel" });
        if (this.tab === "review") this.renderReview(panel);
        if (this.tab === "exposure") this.renderExposure(panel);
        if (this.tab === "active") this.renderActive(panel);
        if (this.tab === "lineage") this.renderLineage(panel);
    }

    renderCounts(parent, counts) {
        const cards = parent.createDiv({ cls: "amh-kpis" });
        const stats = [
            ["正式记忆 (Zone A)", counts.active, "allow", () => this.changeTab("active", null, "")],
            ["待审提案 (Proposals)", counts.proposals, "reference", () => this.changeTab("review", "proposals")],
            ["采集待阅 (Captures)", counts.captures, "capture", () => this.changeTab("review", "captures")],
            ["超期预警 (Stale)", counts.stale, counts.stale ? "deny" : "allow", () => this.changeTab("active", null, "stale")],
        ];
        for (const [label, value, tone, activate] of stats) {
            const card = button(cards, "", activate, "amh-kpi");
            card.dataset.tone = tone;
            card.createEl("span", { cls: "amh-kpi-label", text: label });
            card.createEl("span", { cls: "amh-kpi-value", text: String(value) });
            if (label === stats[0][0] && counts.active) {
                const breakdown = Object.entries(counts.by_sensitivity).filter(([, count]) => count > 0);
                const detail = breakdown.map(([level, count]) => `${level} ${count}`).join(" · ");
                const bar = card.createEl("span", { cls: "amh-level-bar", attr: { title: detail, "aria-label": detail } });
                for (const [level, count] of breakdown) {
                    const segment = bar.createEl("span");
                    segment.dataset.tone = LEVEL_COLORS[level] || "capture";
                    segment.style.flexGrow = String(count);
                }
            }
        }
    }

    pills(parent, choices, value, change) {
        const row = parent.createDiv({ cls: "amh-pills" });
        for (const [key, label] of choices) {
            selectButton(row, label, value === key, () => change(key));
        }
    }

    filterNotes(parent, notes, filters, renderList, withHygiene) {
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
        const choices = [["", "全部"], ...SENSITIVITIES.map(level => [level, level])];
        const drawPills = () => {
            filterRow.empty();
            this.pills(filterRow, choices, filters.sensitivity, value => {
                filters.sensitivity = value;
                drawPills();
                update();
            });
        };
        const filterRow = controls.createDiv();
        if (withHygiene) {
            const choices = [["flagged", "⚠️ 仅看异常"], ["stale", "仅看超期预警"]];
            for (const [key, label] of choices) {
                selectButton(fields, label, key === filters.hygiene, () => {
                    filters.hygiene = key === filters.hygiene ? "" : key;
                    this.render();
                });
            }
        }
        const list = parent.createDiv({ cls: "amh-list" });
        const update = () => {
            const query = filters.search.trim().toLocaleLowerCase();
            const visible = notes.filter(note =>
                (!filters.project || note.project === filters.project)
                && (!filters.sensitivity || note.sensitivity === filters.sensitivity)
                && (filters.hygiene !== "flagged" || note.flagged)
                && (filters.hygiene !== "stale" || note.stale_warning)
                && (!query || [note.title, note.summary, note.id].some(
                    value => String(value || "").toLocaleLowerCase().includes(query),
                )),
            );
            list.empty();
            if (visible.length) renderList(list, visible);
            else empty(list, "没有符合条件的条目。");
        };
        search.addEventListener("input", () => {
            filters.search = search.value;
            update();
        });
        project.addEventListener("change", () => {
            filters.project = project.value;
            update();
        });
        drawPills();
        update();
    }

    noteBadges(parent, item) {
        const labels = parent.createEl("span", { cls: "amh-pills" });
        badge(labels, item.sensitivity, LEVEL_COLORS[item.sensitivity]);
        badge(labels, item.type);
        if (item.project) badge(labels, item.project);
        return labels;
    }

    renderReview(parent) {
        const toolbar = parent.createDiv({ cls: "amh-review-toolbar" });
        this.pills(toolbar, [["proposals", "待审提案 Proposals"], ["captures", "外部采集 Captures"]],
            this.queue, queue => this.changeTab("review", queue));
        const proposals = this.queue === "proposals";
        if (proposals) {
            const ids = this.data.proposals.filter(item => item.tier === "L1").map(item => item.id);
            button(toolbar, "⚡ 批量批准 L1", () => {
                new BatchApprovalModal(this.app, ids, () => this.reload(false,
                    ["proposals", "approve-batch", "--tier", "L1", "--confirmed", "--by", "obsidian_ui", "--json"],
                    "L1 批量审批已完成")).open();
            }).disabled = this.busy || ids.length === 0;
        }
        this.filterNotes(parent, this.data[this.queue], this.reviewFilters, (list, items) => {
            for (const item of items) {
                const card = list.createEl("article", { cls: "amh-card" });
                card.createEl("h3", { text: item.title });
                const labels = this.noteBadges(card, item);
                if (proposals && item.tier) {
                    badge(labels, item.tier, { L1: "allow", L2: "reference", L3: "deny" }[item.tier]);
                }
                const meta = proposals
                    ? [item.proposed_by, item.created_at] : [item.captured_by, item.captured_at];
                if (meta.some(Boolean)) card.createDiv({ cls: "amh-muted", text: meta.filter(Boolean).join(" · ") });
                if (!proposals && item.source_id) {
                    button(card, item.source_id, () => this.openNote(item.source_path), "amh-link")
                        .disabled = !item.source_path;
                }
                if (item.summary) card.createEl("p", { cls: "amh-summary", text: item.summary });
                if (item.similar.length) {
                    const similar = card.createDiv({ cls: "amh-pills amh-similar" });
                    similar.createEl("span", { cls: "amh-muted", text: "相似记忆" });
                    for (const match of item.similar) {
                        button(similar, match.id, () => this.openNote(match.path), "amh-pill");
                    }
                }
                const actions = card.createDiv({ cls: "amh-actions" });
                if (proposals) {
                    const review = (action, label, css) =>
                        button(actions, label, () => this.confirmReview(item, action), css);
                    review("approve", "✓ 批准入库", "amh-button mod-cta").disabled = this.busy || !item.approval_target;
                    review("reject", "✕ 驳回", "amh-button amh-reject").disabled = this.busy;
                    button(actions, "📄 查看原文件", () => this.openNote(item.path));
                } else {
                    button(actions, "📄 打开采集节点", () => this.openNote(item.path));
                    button(actions, "🔗 打开原始来源", () => this.openNote(item.source_path)).disabled = !item.source_path;
                }
            }
        });
    }

    confirmReview(item, action) {
        if (this.busy) return;
        new ReviewModal(this.app, item, action, reason => {
            if (action === "approve") {
                return this.reload(false, ["proposals", "approve", item.proposal_key, "--by", "obsidian_ui", "--exact"], "已批准入库");
            }
            return this.reload(true, ["proposals", "reject", item.proposal_key, `--reason=${reason}`, "--exact"], "已驳回提案");
        }).open();
    }

    renderExposure(parent) {
        const agents = this.data.agents;
        if (!agents.length) {
            empty(parent, "权限策略中没有 Agent。");
            return;
        }
        if (!agents.some(agent => agent.id === this.agent)) this.agent = agents[0].id;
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
        }

        const result = this.data.exposure_by_agent[this.agent];
        const totals = parent.createDiv({ cls: "amh-pills amh-totals" });
        for (const [key, labels] of Object.entries(ACCESS)) {
            badge(totals, `${labels.count} ${result[key + "_count"]} 条`, key);
        }
        this.pills(parent, [["", "全部"], ...Object.entries(ACCESS).map(([key, labels]) => [key, labels.filter])],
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
                const row = button(card, "", () => this.openNote(item.path), "amh-row");
                row.createEl("span", { cls: "amh-row-title", text: item.title });
                const labels = this.noteBadges(row, item);
                if (item.pack_id) badge(labels, `pack:${item.pack_id}`);
                if (item.stale_warning) {
                    badge(labels, `超期 · ${item.stale_warning.days_since} 天（阈值 ${item.stale_warning.threshold_days} 天）`, "deny");
                }
                if (item.anchor_missing?.length) badge(labels, "锚点缺失", "deny");
                if (item.invalid_anchors?.length) badge(labels, "锚点无效", "deny");
                if (item.feedback?.misleading >= 2) badge(labels, "多次误导已降权", "deny");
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
                actions.createEl("span", { cls: "amh-muted", text: `有用 ${helpful} · 误导 ${misleading}` });
                for (const [signal, label, notice] of [
                    ["helpful", "👍 有用", "已记录有用反馈"], ["misleading", "👎 误导", "已记录误导反馈"],
                ]) {
                    button(actions, label, () => this.reload(false,
                        ["hygiene", "feedback", item.id, "--signal", signal, "--json"], notice)).disabled = this.busy;
                }
            }
        }, true);
    }

    renderLineage(parent) {
        this.graphButton(parent, "🕸️ 拉开全景力导向图谱");
        const { supersessions, evidence } = this.data.lineage;
        const groups = [
            ["新规替代链 (Supersessions)", supersessions, "new", "old"],
            ["采集证据链 (Captured Evidence)", evidence, "node", "source"],
        ];
        for (const [label, edges, from, to] of groups) {
            parent.createEl("h2", { text: label });
            if (!edges.length) empty(parent, "暂无记录。");
            const list = parent.createDiv({ cls: "amh-list" });
            for (const edge of edges) {
                const row = list.createDiv({ cls: "amh-edge" });
                button(row, edge[from + "_title"], () => this.openNote(edge[from + "_path"]), "amh-edge-node");
                row.createEl("span", { cls: "amh-arrow", text: "→", attr: { "aria-hidden": "true" } });
                button(row, edge[to + "_title"], () => this.openNote(edge[to + "_path"]), "amh-edge-node");
                if (edge.status) badge(row, edge.status);
            }
        }
    }
}

module.exports = class AgentMemoryHubPlugin extends Plugin {
    async onload() {
        this.registerView(VIEW_TYPE, leaf => new GovernanceView(leaf, this));
        const open = () => this.activateView().catch(error => new Notice("无法打开治理台：" + error.message));
        this.addRibbonIcon("shield", "打开 Agent Memory Hub 可视化治理台", open);
        this.addCommand({ id: "open-governance-console", name: "打开可视化治理台", callback: open });
        this.registerObsidianProtocolHandler("agent-memory-hub", async params => {
            const leaf = await open();
            if (leaf && params.graph === "1") await this.openGraph(leaf);
        });
        this.app.workspace.onLayoutReady(() => {
            if (this.app.workspace.getLeavesOfType(VIEW_TYPE).length === 0) void open();
        });
    }

    cli(...args) {
        const basePath = this.app.vault.adapter.getBasePath();
        return runCli(basePath, args);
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
