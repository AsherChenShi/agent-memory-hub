const { Plugin, ItemView, MarkdownView, Modal, Notice } = require("obsidian");
const { execFile } = require("child_process");
const { accessSync, constants } = require("fs");
const path = require("path");

const VIEW_TYPE = "agent-memory-hub-console";
const VIEW_TYPE_INSPECTOR = "agent-memory-hub-inspector";
const VIEW_TITLE = "Agent Memory Hub 治理台";
const DASHBOARD = "obsidian/Dashboard.md";
const LINEAGE_CANVAS = "obsidian/Lineage.canvas";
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
const ACCESS = {
    allow: { badge: "全文可见", count: "允许全文", filter: "全文可见" },
    reference: { badge: "引用级保护", count: "仅引用脱敏", filter: "仅引用保护" },
    deny: { badge: "已拦截隐身", count: "物理拦截隐身", filter: "物理拦截" },
};
const TABS = [
    ["review", "📥 待审审批台"],
    ["debugger", "🔍 召回调试台"],
    ["conflicts", "⚖️ 冲突裁决台"],
    ["exposure", "🛡️ Agent 暴露面模拟器"],
    ["active", "📚 正式记忆巡检"],
    ["timeline", "🕒 演化时间线"],
    ["lineage", "🧬 记忆血缘与演进"],
];
const TIMELINE_LABELS = {
    created: "创建", approved: "批准", recalled: "撤回", updated: "更新", superseded: "被替代", feedback: "反馈",
};
const FILTERED_LABELS = {
    denied_count: "权限拦截", redacted_count: "引用脱敏", anchor_demoted_count: "锚点降权",
    feedback_demoted_count: "反馈降权", budget_omitted_count: "超出预算",
};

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
    return { search: "", project: "", sensitivity: "", hygiene: "" };
}

function pendingTotal(summary) {
    const { L1, L2, L3 } = summary.pending_by_tier;
    return L1 + L2 + L3;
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
            const destination = contentEl.createEl("p", { text: "审批结果位置 " });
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
        }).open();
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
        this.tab = "review";
        this.queue = "proposals";
        this.reviewFilters = noteFilters();
        this.reviewSelection = {};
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
            if (sync) await this.plugin.cli("obsidian", "sync");
            this.data = await this.plugin.loadGovernanceData();
        } catch (error) {
            this.error = error.message;
            new Notice("治理台：" + error.message);
        } finally {
            this.busy = false;
            if (!this.closed) this.render();
        }
        return result;
    }

    openNote(notePath) {
        this.plugin.openNote(notePath, this.leaf);
    }

    graphButton(parent, label) {
        button(parent, label, () => this.plugin.openGraph(this.leaf));
    }

    changeTab(tab, queue, hygiene) {
        this.tab = tab;
        this.focusedStudioKey = null;
        if (queue) this.queue = queue;
        if (hygiene !== undefined) this.activeFilters.hygiene = hygiene;
        this.render();
    }

    render() {
        const { root, data } = this;
        this.visibleStudio?.unmount();
        this.visibleStudio = null;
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

        this.renderActions(root, data.action_summary, data.counts.by_sensitivity);
        const tabs = root.createEl("nav", { cls: "amh-tabs", attr: { "aria-label": "治理台页面" } });
        for (const [tab, label] of TABS) {
            selectButton(tabs, label, tab === this.tab, () => this.changeTab(tab), "amh-tab");
        }
        const panel = root.createDiv({ cls: "amh-panel" });
        if (this.tab === "review") this.renderReview(panel);
        if (this.tab === "debugger") this.renderDebugger(panel);
        if (this.tab === "conflicts") this.renderConflicts(panel);
        if (this.tab === "exposure") this.renderExposure(panel);
        if (this.tab === "active") this.renderActive(panel);
        if (this.tab === "timeline") this.renderTimeline(panel);
        if (this.tab === "lineage") this.renderLineage(panel);
    }

    renderActions(parent, summary, sensitivityCounts) {
        const cards = parent.createDiv({ cls: "amh-kpis" });
        const { L1, L2, L3 } = summary.pending_by_tier;
        const { conflicts_count: conflicts, flagged_count: flagged, emergency_mode: mode } = summary;
        const clear = "✓ 无需处理";
        const stats = [
            ["待审批", pendingTotal(summary), `L1 ${L1} / L2 ${L2} / L3 ${L3}`, "reference",
                () => this.changeTab("review", "proposals")],
            ["冲突待裁决", conflicts, String(conflicts), "deny", () => this.changeTab("conflicts")],
            ["异常巡检", flagged, String(flagged), "reference", () => this.changeTab("active", null, "flagged")],
            ["熔断状态", mode !== "normal", mode, "deny", () => this.openNote(DASHBOARD)],
        ];
        for (const [label, needsAction, value, tone, activate] of stats) {
            const card = button(cards, "", activate, "amh-kpi");
            card.dataset.tone = needsAction ? tone : "allow";
            card.createEl("span", { cls: "amh-kpi-label", text: label });
            card.createEl("span", { cls: "amh-kpi-value", text: needsAction ? value
                : `${clear}${label === "熔断状态" ? " (normal)" : ""}` });
        }
        const breakdown = Object.entries(sensitivityCounts).filter(([, count]) => count > 0);
        if (breakdown.length) {
            const detail = "正式记忆敏感级别 · " + breakdown.map(([level, count]) => `${level} ${count}`).join(" · ");
            const bar = parent.createDiv({ cls: "amh-level-bar", attr: { title: detail, "aria-label": detail, role: "img" } });
            for (const [level, count] of breakdown) {
                const segment = bar.createEl("span");
                segment.dataset.tone = LEVEL_COLORS[level] || "capture";
                segment.style.flexGrow = String(count);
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
        const levels = new Set([...SENSITIVITIES, ...notes.map(note => note.sensitivity).filter(Boolean)]);
        const choices = [["", "全部"], ...[...levels].map(level => [level, level])];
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
            if (!visible.length) empty(list, "没有符合条件的条目。");
            renderList(list, visible);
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
        if (this.focusedStudioKey) {
            const studio = this.studios.get(this.focusedStudioKey);
            const detail = parent.createDiv({ cls: "amh-detail-pane amh-focused-detail" });
            button(detail, "返回队列", () => this.changeTab("review"));
            detail.createEl("h3", { text: studio.item.title });
            button(detail, "📄 查看原文件", () => this.openNote(studio.item.path));
            this.mountStudio(detail, studio);
            return;
        }
        const split = parent.createDiv({ cls: "amh-split-layout" });
        const master = split.createDiv({ cls: "amh-master-pane" });
        const detail = split.createDiv({ cls: "amh-detail-slot" });
        const toolbar = master.createDiv({ cls: "amh-review-toolbar" });
        this.pills(toolbar, [
            ["proposals", `待审批提案 (${this.data.proposals.length})`],
            ["captures", `外部采集 Captures (${this.data.captures.length})`],
        ],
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
        this.filterNotes(master, this.data[this.queue], this.reviewFilters, (list, items) => {
            let selected = items.find(item => item.id === this.reviewSelection[this.queue]) || items[0];
            const rows = [];
            const showDetail = () => {
                this.visibleStudio?.unmount();
                this.visibleStudio = null;
                detail.empty();
                if (selected) this.renderReviewDetail(detail, selected, proposals);
            };
            const markSelection = () => {
                for (const [item, card] of rows) {
                    card.classList.toggle("is-selected", item === selected);
                    card.setAttribute("aria-pressed", String(item === selected));
                }
            };
            const queue = list.createDiv({ cls: "amh-master-list" });
            for (const item of items) {
                const card = queue.createEl("article", {
                    cls: "amh-master-card", attr: { role: "button", tabindex: "0" },
                });
                const select = () => {
                    this.reviewSelection[this.queue] = item.id;
                    selected = item;
                    markSelection();
                    showDetail();
                };
                card.addEventListener("click", select);
                card.addEventListener("keydown", event => {
                    if (event.key !== "Enter" && event.key !== " ") return;
                    event.preventDefault();
                    select();
                });
                rows.push([item, card]);
                card.createEl("h3", { text: item.title });
                const labels = this.noteBadges(card, item);
                badge(labels, item.scope || (item.project ? "project" : "global"));
                if (item.tier) badge(labels, item.tier, { L1: "allow", L2: "reference", L3: "deny" }[item.tier]);
                if (item.summary) card.createEl("p", { cls: "amh-summary", text: item.summary });
            }
            markSelection();
            showDetail();
        });
    }

    renderReviewDetail(parent, item, proposals) {
        const detail = parent.createDiv({ cls: "amh-detail-pane" });
        detail.createEl("h3", { text: item.title });
        const labels = this.noteBadges(detail, item);
        if (item.approval_target) badge(labels, `→ ${item.approval_target}`);
        const provenance = proposals ? [item.proposed_by, item.created_at] : [item.captured_by, item.captured_at];
        if (provenance.some(Boolean)) badge(labels, provenance.filter(Boolean).join(" · "));
        if (item.summary) detail.createEl("p", { cls: "amh-summary", text: item.summary });
        const key = item.path || item.id;
        const session = this.studios.get(key);
        const studio = this.openStudioKey === key ? session : null;
        const actions = detail.createDiv({ cls: "amh-actions" });
        button(actions, studio ? "收起定稿工作台" : proposals ? "✨ 对话改写 / 编辑定稿" : "✨ 对话改写并入库", () => {
            if (studio) {
                this.openStudioKey = null;
                this.render();
            } else {
                this.openStudio(item);
            }
        }).disabled = this.busy;
        if (proposals) {
            button(actions, "✓ 批准入库", () => this.confirmReview(item, "approve"), "amh-button mod-cta")
                .disabled = this.busy || !item.approval_target
                    || Boolean(session?.loading || session?.busy || session?.dirty || session?.conflict || studio?.editable);
            button(actions, "✕ 驳回", () => this.confirmReview(item, "reject"), "amh-button amh-reject")
                .disabled = this.busy;
        } else {
            button(actions, "🔗 打开原始来源", () => this.openNote(item.source_path)).disabled = !item.source_path;
        }
        button(actions, "📄 查看原文件", () => this.openNote(item.path));
        const related = detail.createDiv({ cls: "amh-pills amh-similar" });
        if (item.source_id && item.source_path) {
            button(related, item.source_id, () => this.openNote(item.source_path), "amh-pill");
        }
        if (item.similar?.length) {
            related.createEl("span", { cls: "amh-muted", text: "相似记忆" });
            for (const match of item.similar) button(related, match.id, () => this.openNote(match.path), "amh-pill");
        }
        if (studio) this.mountStudio(detail, studio);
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
        this.reviewFilters = noteFilters();
        this.reviewSelection.proposals = id;
        this.openStudioKey = null;
        this.focusedStudioKey = null;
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
        const usage = `预算用量 ${used} / ${limit}`;
        parent.createEl("h2", { text: title });
        parent.createDiv({ cls: "amh-muted", text: usage });
        parent.createEl("progress", { cls: "amh-budget", attr: {
            "aria-label": usage, max: String(limit), value: String(used),
        } });
        parent.createEl("pre", { cls: "amh-pack", text: pack.content || "预算不足以显示 Context Pack。" });
        const totals = parent.createDiv({ cls: "amh-pills" });
        for (const [field, label] of Object.entries(FILTERED_LABELS)) {
            badge(totals, `${label} ${pack.filtered_summary[field] || 0}`);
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
                this.reviewFilters = noteFilters();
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
                badge(labels, `召回 ${item.recall_count ?? 0} 次`);
                if (item.topic_key) badge(labels, item.topic_key);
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
                if (item.path.startsWith("wiki/")) {
                    button(actions, "✨ 对话改写提案", () => this.openStudio(item, true)).disabled = this.busy;
                }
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
        const feed = parent.createDiv({ cls: "amh-list" });
        for (const event of visible) {
            const row = feed.createEl("article", { cls: "amh-card amh-timeline-event" });
            const meta = row.createDiv({ cls: "amh-pills" });
            badge(meta, TIMELINE_LABELS[event.kind] || event.kind);
            meta.createEl("time", { cls: "amh-muted", text: event.timestamp, attr: { datetime: event.timestamp } });
            if (event.project) badge(meta, event.project);
            button(row, event.title || event.id, () => this.openNote(event.path), "amh-link");
            if (event.detail) row.createDiv({ cls: "amh-muted", text: event.detail });
        }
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
    async onload() {
        this.registerView(VIEW_TYPE, leaf => new GovernanceView(leaf, this));
        this.registerView(VIEW_TYPE_INSPECTOR, leaf => new InspectorView(leaf, this));
        const open = () => this.activateView().catch(error => new Notice("无法打开治理台：" + error.message));
        this.addRibbonIcon("shield", "打开 Agent Memory Hub 可视化治理台", open);
        this.addCommand({ id: "open-governance-console", name: "打开可视化治理台", callback: open });
        this.addCommand({ id: "open-inspector-sidebar", name: "打开当前笔记透视侧栏",
            callback: () => this.runCommand(() => this.openInspector()) });
        this.addCommand({ id: "approve-active-proposal", name: "批准当前打开的提案笔记",
            callback: () => this.runCommand(() => this.approveActiveProposal()) });
        this.addCommand({ id: "flag-active-memory-misleading", name: "标记当前打开记忆为误导",
            callback: () => this.runCommand(() => this.flagActiveMemory()) });
        const { workspace } = this.app;
        this.activeNotePath = this.currentMarkdownPath();
        this.registerEvent(workspace.on("active-leaf-change", leaf => this.inspectActiveLeaf(leaf)));
        this.registerEvent(workspace.on("file-open", file => {
            if (file) return this.inspectFile(file);
        }));
        const statusEl = this.addStatusBarItem();
        this.statusButton = button(statusEl, "🛡️ AMH: 正在读取…", open, "amh-status");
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
            const summary = data.action_summary;
            this.statusButton.setText(
                `🛡️ AMH: ${summary.emergency_mode} · 待审 ${pendingTotal(summary)} · 冲突 ${summary.conflicts_count}`,
            );
            return data;
        } catch (error) {
            this.statusButton.setText("🛡️ AMH: 数据不可用");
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
        if (!item.found || item.status !== "proposed" || !item.proposal_key || !item.approval_target) {
            new Notice("当前笔记没有可批准的待审提案。");
            return;
        }
        new ReviewModal(this.app, item, "approve", () => this.runCommand(async () => {
            await this.cli("proposals", "approve", item.proposal_key, "--by", "obsidian_ui", "--exact");
            new Notice("已批准入库");
            await this.refreshGovernance();
        })).open();
    }

    async flagActiveMemory() {
        const notePath = this.currentMarkdownPath();
        if (!notePath) {
            new Notice("请先打开正式记忆笔记。");
            return;
        }
        const item = await this.inspectNote(notePath);
        if (!item.found || item.status !== "active" || !/^(wiki|profile|agents|projects)\//.test(item.path)) {
            new Notice("当前笔记没有正式记忆。");
            return;
        }
        await this.cli("hygiene", "feedback", item.id, "--signal", "misleading", "--json");
        new Notice("已记录误导反馈");
        if (this.activeNotePath === notePath) await this.inspectFile({ path: notePath }, true);
        await this.refreshGovernance();
    }

    async refreshGovernance() {
        const view = this.app.workspace.getLeavesOfType(VIEW_TYPE)[0]?.view;
        if (view instanceof GovernanceView) await view.reload(false);
        else await this.loadGovernanceData();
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
