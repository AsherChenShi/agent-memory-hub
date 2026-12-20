const FIELDS = [
    ["title", "标题"], ["type", "类型"], ["scope", "范围"], ["project", "项目"],
    ["sensitivity", "敏感度"], ["topic_key", "冲突主题键"], ["valid_from", "有效期开始"],
    ["valid_until", "有效期截止"], ["applies_when", "适用条件"],
];

export function bodyDiff(before, after) {
    const oldLines = before ? before.split("\n") : [];
    const newLines = after ? after.split("\n") : [];
    const lines = [];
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
            } else lines.push(["add", newLines[j++]]);
        }
    } else {
        for (let i = start; i < oldEnd; i++) lines.push(["del", oldLines[i]]);
        for (let j = start; j < newEnd; j++) lines.push(["add", newLines[j]]);
    }
    for (let i = oldEnd; i < oldLines.length; i++) lines.push(["ctx", oldLines[i]]);
    return lines;
}

export function diffView(ui, before, after) {
    const diff = ui.el("div", "", "diff");
    for (const [kind, line] of bodyDiff(before, after)) {
        diff.append(ui.el("div", ({ctx: "  ", add: "+ ", del: "- "})[kind] + line, kind));
    }
    return diff;
}

const EVIDENCE_HEALTH = {
    verified: "已核验",
    stale_dirty: "引文已变更",
    contested: "冲突待审",
    unverified: "待核验",
};

export function evidencePosition(locator) {
    return [
        locator.page_no != null && `第 ${locator.page_no} 页`,
        locator.line_start != null && `第 ${locator.line_start}–${locator.line_end ?? locator.line_start} 行`,
        locator.time_start_ms != null && `${locator.time_start_ms}–${locator.time_end_ms ?? locator.time_start_ms} ms`,
    ].filter(Boolean).join(" · ") || "分段锚点";
}

export function evidenceDrawer(container, ui) {
    const {el, button, api} = ui;
    const badges = el("div", "", "actions den-health");
    badges.hidden = true;
    const panel = el("aside", "", "section stack den-evidence");
    panel.hidden = true;
    panel.id = "studio-den-evidence";
    panel.setAttribute("aria-labelledby", "studio-den-heading");
    const heading = el("h3", "证据原文");
    heading.id = "studio-den-heading";
    heading.tabIndex = -1;
    const list = el("div", "", "stack");
    const original = el("div", "", "stack den-original");
    original.setAttribute("aria-live", "polite");
    let selected = 0;
    let opener;
    const close = button("关闭原文", () => {
        selected += 1;
        panel.hidden = true;
        container.classList.remove("den-open");
        opener?.setAttribute("aria-expanded", "false");
        opener?.focus();
    });
    panel.append(heading, close, list, original);
    container.append(panel);

    async function loadSpan(ref) {
        const request = ++selected;
        original.replaceChildren(el("p", "正在读取原文…", "muted"));
        try {
            const span = await api(`/api/den/span?span_id=${encodeURIComponent(ref.span_id)}`);
            if (request !== selected) return;
            const context = el("blockquote", "", "den-quote");
            context.append(el("span", span.context.before), el("mark", span.context.highlight),
                el("span", span.context.after));
            original.replaceChildren(el("h4", span.title),
                el("p", `${evidencePosition(span.locator)} · ${span.hash_valid && ref.pin_matches ? "引文校验通过" : "引文待复核"}`, "muted"),
                context);
        } catch {
            if (request === selected) original.replaceChildren(el("p", "原文暂不可用。", "muted"));
        }
    }

    async function load(memoryId) {
        try {
            const result = await api(`/api/den/card-evidence?memory_id=${encodeURIComponent(memoryId)}`);
            if (!result.claims.length) return;
            for (const [status, label] of Object.entries(EVIDENCE_HEALTH)) {
                if (!result.health[status]) continue;
                const badge = el("span", `${label} ${result.health[status]}`, `den-badge ${status}`);
                badge.title = label;
                badges.append(badge);
            }
            let first;
            for (const claim of result.claims) {
                const group = el("section", "", "stack den-claim");
                group.append(el("p", claim.statement || claim.dirty_reason || "证据待核验"));
                for (const ref of claim.span_refs) {
                    first ??= ref;
                    group.append(button(`${ref.title} · ${evidencePosition(ref.locator)}`, () => loadSpan(ref)));
                }
                list.append(group);
            }
            opener = button("核对证据原文", () => {
                panel.hidden = false;
                container.classList.add("den-open");
                opener.setAttribute("aria-expanded", "true");
                heading.focus();
                if (first) void loadSpan(first);
            });
            opener.setAttribute("aria-controls", panel.id);
            opener.setAttribute("aria-expanded", "false");
            badges.append(opener);
            badges.hidden = false;
        } catch {
            // Ordinary notes can be opened even if evidence is unavailable.
        }
    }
    return {badges, panel, load};
}

export async function openStudio(dialog, identifier, ui, options) {
    if (dialog.open || dialog.dataset.loading) return;
    const {el, button, field, select, input, textarea, empty, ask, api, labelFor, renderError} = ui;
    const labeled = (key, values) => values.map(value => [value, labelFor(key, value)]);
    const endpoint = options.entry ? "/api/proposals/action" : "/api/studio";
    const post = (action, data = {}) => api("/api/studio", {action, id: item.path ?? identifier, ...data});
    dialog.dataset.loading = "true";
    let item;
    try {
        item = await api(endpoint, {action: options.entry ?? "open", id: identifier});
    } finally {
        delete dialog.dataset.loading;
    }
    if (!item.editable) {
        const error = new Error("该条目仅供查看。");
        error.detail = item.readonly_reason;
        throw error;
    }

    let baseline = {...item.draft};
    let history = item.chat_history ?? [];
    let undo = [];
    let busy = false;
    let conflict = false;
    let showDiff = false;

    const title = el("h2", "AI 协同修订");
    title.id = "studio-title";
    dialog.setAttribute("aria-labelledby", title.id);
    const subtitle = el("p", "", "muted");
    const close = button("关闭", () => discard());
    const head = el("header", "", "dialog-header");
    const heading = el("div");
    heading.append(title, subtitle);
    head.append(heading, close);
    const banner = el("div", "", "banner error");
    banner.setAttribute("role", "alert");
    banner.hidden = true;
    const columns = el("div", "", "split den-studio-layout");
    const editor = el("section", "", "section stack");
    editor.setAttribute("aria-label", "草稿编辑");
    const chat = el("section", "", "section stack");
    chat.setAttribute("aria-label", "协同对话");
    const fields = el("div", "", "grid");
    const body = textarea(baseline.body, 13);
    const preview = el("div");
    preview.hidden = true;
    const bodyLabel = field("正文（Markdown）", body);
    const log = el("div", "", "chat-log stack");
    log.setAttribute("role", "log");
    log.setAttribute("aria-label", "协同对话记录");
    const backend = select(labeled("backend", item.available_backends), "rule-assist");
    const instruction = textarea("", 3);
    instruction.maxLength = 4000;
    const send = button("发送修订指令", () => run(refine), "primary");
    const undoButton = button("撤销", () => {
        if (undo.length) fill(undo.pop());
    });
    const reset = button("重置草稿", () => {
        undo.push(draft());
        fill(baseline);
    });
    const diffButton = button("显示差异", () => {
        showDiff = !showDiff;
        redrawDiff();
    });
    const reload = button("查看磁盘版本", () => run(compareDisk));
    reload.hidden = true;
    const save = button("保存草稿", () => run(() => persist(false)), "primary");
    const approve = button("保存并批准此版本", () => run(() => persist(true)), "danger");
    const tools = el("div", "", "actions");
    const footer = el("footer", "", "actions");
    tools.append(diffButton, undoButton, reset);
    footer.append(save, approve, reload);
    editor.append(fields, tools, bodyLabel, preview);
    chat.append(el("h3", "协同对话"), log, field("推理后端", backend),
        field("修订要求", instruction), send);
    columns.append(editor, chat);
    const evidence = evidenceDrawer(columns, ui);
    heading.append(evidence.badges);
    dialog.replaceChildren(head, banner, columns, footer);

    const controls = new Map();
    for (const [key, label] of FIELDS) {
        let control;
        if (key === "type") control = select(labeled(key, [...new Set([baseline[key], ...options.types])]), baseline[key]);
        else if (key === "scope") control = select(labeled(key, [...new Set([baseline[key], "global", "project"])]), baseline[key]);
        else if (key === "sensitivity") control = select(labeled(key, options.sensitivities.filter(value => value !== "secret")), baseline[key]);
        else control = input(key === "valid_from" || key === "valid_until" ? "date" : "text", baseline[key]);
        control.name = key;
        controls.set(key, control);
        fields.append(field(label, control));
    }
    controls.set("body", body);

    function draft() {
        return Object.fromEntries([...controls].map(([key, control]) => [key, control.value]));
    }

    function fill(value) {
        for (const [key, control] of controls) control.value = value[key] ?? "";
        redrawDiff();
        buttons();
    }

    function buttons() {
        for (const control of [...controls.values(), backend, instruction, send, save, approve, undoButton, reset, reload, close]) {
            control.disabled = busy;
        }
        undoButton.disabled ||= !undo.length;
        save.disabled ||= conflict;
        send.disabled ||= conflict;
        approve.disabled ||= conflict;
        approve.hidden = item.kind !== "proposal";
        reload.hidden = !conflict;
        subtitle.textContent = [item.id, labelFor("operation", item.operation), item.tier].filter(Boolean).join(" · ");
    }

    function redrawDiff() {
        bodyLabel.hidden = showDiff;
        preview.hidden = !showDiff;
        diffButton.textContent = showDiff ? "编辑正文" : "显示差异";
        diffButton.setAttribute("aria-pressed", String(showDiff));
        if (showDiff) {
            preview.replaceChildren();
            for (const [key, label] of FIELDS) {
                if (baseline[key] !== controls.get(key).value) {
                    preview.append(el("p", [label, labelFor(key, baseline[key]) || "—", "→",
                        labelFor(key, controls.get(key).value) || "—"].join(" ")));
                }
            }
            preview.append(diffView(ui, baseline.body, body.value));
        }
    }

    function renderHistory() {
        log.replaceChildren();
        for (const turn of history) {
            const entry = el("div", "", "chat-message");
            entry.dataset.role = turn.role;
            entry.append(el("strong", turn.role === "assistant" ? "协作者" : "你"),
                el("p", turn.content));
            log.append(entry);
        }
        if (!history.length) empty(log, "输入一条指令开始修订。");
        log.scrollTop = log.scrollHeight;
    }

    async function run(operation) {
        if (busy) return;
        busy = true;
        banner.hidden = true;
        buttons();
        try {
            await operation();
        } catch (error) {
            if (error.data?.saved) {
                const saved = error.data.saved;
                adopt(saved, false);
            } else if (error.status === 409) {
                conflict = true;
            }
            banner.hidden = false;
            renderError(banner, error, conflict ? "草稿仍保留，可查看磁盘版本后合并。\n" : "");
        } finally {
            busy = false;
            buttons();
        }
    }

    async function refine() {
        const prompt = instruction.value.trim();
        if (!prompt) throw new Error("请输入修订指令。");
        const current = draft();
        const result = await post("chat", {
            revision: item.revision, draft: current, instruction: prompt, backend: backend.value,
            history: history.slice(-12),
        });
        undo.push(current);
        history = result.chat_history;
        fill(result.draft);
        instruction.value = "";
        renderHistory();
    }

    function adopt(saved, replaceDraft = true) {
        item = {...item, ...saved, kind: "proposal"};
        baseline = {...saved.draft};
        undo = [];
        if (replaceDraft) fill(baseline);
    }

    async function persist(approval) {
        const current = draft();
        if (approval && !await ask("确认保存并批准", {
            description: "批准会把已审阅草稿写入正式记忆。请核对版本、风险和目标位置。",
            items: [current.title, item.id, item.tier, item.target_path].filter(Boolean),
            action: "批准此版本", danger: true,
        })) return;
        const saved = await post(approval ? "save-and-approve" : "save", {
            revision: item.revision, draft: current, confirmed: approval,
            ...(approval ? {expected_tier: item.tier, expected_target: item.target_path} : {}),
        });
        if (saved.approval) {
            dialog.close();
            await options.onSaved(saved.approval.to, "草稿已批准。");
            return;
        }
        const previousPath = item.path;
        adopt(saved);
        if (saved.path !== previousPath) {
            // The source's chat is kept with the source item. The proposal now
            // has its own editable draft and approval revision.
            history = [];
            renderHistory();
        }
        await options.onSaved(saved.path, "草稿已保存。");
    }

    async function compareDisk() {
        const latest = await post("open");
        if (!latest.editable) throw new Error("磁盘版本仅供查看。");
        if (!await ask("比对磁盘版本", {
            description: "确认后使用最新版本作为基线，你的草稿保留。检查差异并手动合并后再保存。",
            content: diffView(ui, latest.draft.body, body.value), action: "保留草稿并更新基线",
        })) return;
        item = latest;
        baseline = {...latest.draft};
        conflict = false;
        showDiff = true;
        redrawDiff();
    }

    async function discard() {
        if (busy) return;
        const changed = JSON.stringify(draft()) !== JSON.stringify(Object.fromEntries(
            [...controls.keys()].map(key => [key, baseline[key] ?? ""]),
        ));
        if (changed && !await ask("关闭未保存的草稿", {
            description: "关闭会丢弃本次尚未保存的编辑。",
            action: "丢弃并关闭", danger: true,
        })) return;
        dialog.close();
    }

    dialog.oncancel = event => { event.preventDefault(); discard(); };
    buttons();
    renderHistory();
    dialog.showModal();
    if (item.id) void evidence.load(item.id);
}
