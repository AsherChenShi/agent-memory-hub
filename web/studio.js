const FIELDS = [
    ["title", "标题", "Title"], ["type", "类型", "Type"], ["scope", "范围", "Scope"],
    ["project", "项目", "Project"], ["sensitivity", "敏感度", "Sensitivity"],
    ["topic_key", "冲突主题键", "Topic key"], ["valid_from", "有效期开始", "Valid from"],
    ["valid_until", "有效期截止", "Valid until"], ["applies_when", "适用条件", "Applies when"],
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

export async function openStudio(dialog, identifier, ui, options) {
    if (dialog.open || dialog.dataset.loading) return;
    const {el, t, button, field, select, input, textarea, badge, empty, ask, api} = ui;
    const endpoint = options.entry ? "/api/proposals/action" : "/api/studio";
    const post = (action, data = {}) => api("/api/studio", {action, id: item.path ?? identifier, ...data});
    dialog.dataset.loading = "true";
    let item;
    try {
        item = await api(endpoint, {action: options.entry ?? "open", id: identifier});
    } finally {
        delete dialog.dataset.loading;
    }
    if (!item.editable) throw new Error(item.readonly_reason || t("该条目仅供查看。", "This item is read-only."));

    let baseline = {...item.draft};
    let history = item.chat_history ?? [];
    let undo = [];
    let busy = false;
    let conflict = false;
    let showDiff = false;

    const title = el("h2", t("AI 协同修订", "AI Co-authoring Studio"));
    title.id = "studio-title";
    dialog.setAttribute("aria-labelledby", title.id);
    const subtitle = el("p", "", "muted");
    const close = button(t("关闭", "Close"), () => discard());
    const head = el("header", "", "dialog-header");
    const heading = el("div");
    heading.append(title, subtitle);
    head.append(heading, close);
    const banner = el("div", "", "banner error");
    banner.setAttribute("role", "alert");
    banner.hidden = true;
    const columns = el("div", "", "split");
    const editor = el("section", "", "section stack");
    const chat = el("section", "", "section stack");
    const fields = el("div", "", "grid");
    const body = textarea(baseline.body, 13);
    const preview = el("div");
    preview.hidden = true;
    const bodyLabel = field("Markdown", body);
    const log = el("div", "", "chat-log stack");
    log.setAttribute("role", "log");
    const backend = select(item.available_backends, "rule-assist");
    const instruction = textarea("", 3);
    instruction.maxLength = 4000;
    const send = button(t("发送修订指令", "Send revision request"), () => run(refine), "primary");
    const undoButton = button(t("撤销", "Undo"), () => {
        if (undo.length) fill(undo.pop());
    });
    const reset = button(t("重置草稿", "Reset draft"), () => {
        undo.push(draft());
        fill(baseline);
    });
    const diffButton = button(t("显示差异", "Show diff"), () => {
        showDiff = !showDiff;
        redrawDiff();
    });
    const reload = button(t("查看磁盘版本", "View disk version"), () => run(compareDisk));
    reload.hidden = true;
    const save = button(t("保存草稿", "Save draft"), () => run(() => persist(false)), "primary");
    const approve = button(t("保存并精确批准", "Save & exact approve"), () => run(() => persist(true)), "danger");
    const tools = el("div", "", "actions");
    const footer = el("footer", "", "actions");
    tools.append(diffButton, undoButton, reset);
    footer.append(save, approve, reload);
    editor.append(fields, tools, bodyLabel, preview);
    chat.append(el("h3", t("协同对话", "Revision chat")), log, field(t("推理后端", "Inference backend"), backend),
        field(t("修订要求", "Revision instruction"), instruction), send);
    columns.append(editor, chat);
    dialog.replaceChildren(head, banner, columns, footer);

    const controls = new Map();
    for (const [key, zh, en] of FIELDS) {
        let control;
        if (key === "type") control = select([...new Set([baseline[key], ...options.types])], baseline[key]);
        else if (key === "scope") control = select([...new Set([baseline[key], "global", "project"])], baseline[key]);
        else if (key === "sensitivity") control = select(options.sensitivities.filter(value => value !== "secret"), baseline[key]);
        else control = input(key === "valid_from" || key === "valid_until" ? "date" : "text", baseline[key]);
        controls.set(key, control);
        fields.append(field(t(zh, en), control));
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
        subtitle.textContent = [item.id, item.operation, item.tier].filter(Boolean).join(" · ");
    }

    function redrawDiff() {
        bodyLabel.hidden = showDiff;
        preview.hidden = !showDiff;
        diffButton.textContent = showDiff ? t("编辑正文", "Edit body") : t("显示差异", "Show diff");
        diffButton.setAttribute("aria-pressed", String(showDiff));
        if (showDiff) {
            preview.replaceChildren();
            for (const [key, zh, en] of FIELDS) {
                if (baseline[key] !== controls.get(key).value) {
                    preview.append(el("p", [t(zh, en), baseline[key] || "—", "→", controls.get(key).value || "—"].join(" ")));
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
            entry.append(badge(turn.role === "assistant" ? t("协作者", "Co-author") : t("你", "You")),
                el("p", turn.content));
            log.append(entry);
        }
        if (!history.length) empty(log, t("输入一条指令开始修订。", "Enter a revision instruction."));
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
            banner.textContent = (conflict ? t("磁盘内容已变化。你的草稿仍在，可查看磁盘版本后合并。\n",
                "The file changed on disk. Your draft is preserved. Compare versions before merging.\n") : "") + error.message;
        } finally {
            busy = false;
            buttons();
        }
    }

    async function refine() {
        const prompt = instruction.value.trim();
        if (!prompt) throw new Error(t("请输入修订指令。", "Enter a revision instruction."));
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
        if (approval && !await ask(t("确认保存并批准", "Confirm save and approval"), {
            description: t("批准会把已审阅草稿写入正式记忆。请核对版本、风险和目标位置。",
                "Approval will write the reviewed draft to canonical memory. Verify the revision, risk and target."),
            items: [current.title, item.id, item.tier, item.target_path].filter(Boolean),
            action: t("批准此版本", "Approve this version"), danger: true,
        })) return;
        const saved = await post(approval ? "save-and-approve" : "save", {
            revision: item.revision, draft: current, confirmed: approval,
            ...(approval ? {expected_tier: item.tier, expected_target: item.target_path} : {}),
        });
        if (saved.approval) {
            dialog.close();
            await options.onSaved(saved.approval.to, t("草稿已批准。", "Draft approved."));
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
        await options.onSaved(saved.path, t("草稿已保存。", "Draft saved."));
    }

    async function compareDisk() {
        const latest = await post("open");
        if (!latest.editable) throw new Error(latest.readonly_reason || t("磁盘版本仅供查看。", "Disk version is read-only."));
        if (!await ask(t("比对磁盘版本", "Compare with disk"), {
            description: t("确认后使用最新版本作为基线，你的草稿保留。检查差异并手动合并后再保存。",
                "Use the latest revision as the baseline and keep your draft. Review the differences and merge before saving."),
            content: diffView(ui, latest.draft.body, body.value), action: t("保留草稿并更新基线", "Keep draft and update baseline"),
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
        if (changed && !await ask(t("关闭未保存的草稿", "Close unsaved draft"), {
            description: t("关闭会丢弃本次尚未保存的编辑。", "Closing will discard your unsaved edits."),
            action: t("丢弃并关闭", "Discard and close"), danger: true,
        })) return;
        dialog.close();
    }

    dialog.oncancel = event => { event.preventDefault(); discard(); };
    buttons();
    renderHistory();
    dialog.showModal();
}
