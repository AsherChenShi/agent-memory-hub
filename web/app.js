import {mountGraph} from "./graph.js";
import {diffView, openStudio} from "./studio.js";

export const TABS = [
    ["overview", "◈", "总览驾驶舱", "Overview"], ["health", "◷", "健康与维护", "Health & maintenance"],
    ["review", "▤", "待审审批台", "Review inbox"], ["conflicts", "⇄", "冲突裁决台", "Conflicts"],
    ["dreaming", "◇", "Dreaming 待审", "Dreaming review"],
    ["graph", "◎", "知识图谱与血缘", "Knowledge graph"], ["active", "▱", "正式记忆库", "Canonical memory"],
    ["timeline", "↝", "演化时间线", "Timeline"], ["debugger", "⌘", "召回调试台", "Recall debugger"],
    ["exposure", "◉", "Agent 暴露面", "Agent exposure"], ["workboard", "⊞", "临时任务工作板", "Task workboard"],
];
const GROUPS = {
    overview: ["态势与维护", "Monitor"], review: ["审批与治理", "Govern"],
    graph: ["图谱与知识库", "Explore"], debugger: ["调试与权限", "Inspect"],
    workboard: ["任务协作", "Collaborate"],
};
const FILTERED = {
    denied_count: ["权限拦截", "Access denied"],
    redacted_count: ["引用脱敏", "Reference redacted"],
    anchor_demoted_count: ["锚点降权", "Anchor demotion"],
    feedback_demoted_count: ["反馈降权", "Feedback demotion"],
    budget_omitted_count: ["超出预算", "Over token budget"],
    suppressed_low_utility_count: ["默认包低效抑制", "Low-utility suppression"],
};
const ACCESS = {allow: ["全文", "Full"], reference: ["引用", "Reference"], deny: ["拒绝", "Denied"]};
const EVENTS = {
    created: ["创建", "Created"], approved: ["批准", "Approved"], updated: ["更新", "Updated"],
    superseded: ["被替代", "Superseded"], recalled: ["撤回", "Recalled"], expired: ["已标记过期", "Expired"], feedback: ["反馈", "Feedback"],
};
const AGES = ["0–30", "31–90", "91–180", "181+", "unknown"];
const STALE = {
    decay: ["衰减降权", "Decay-ranked"], protected: ["排序保护", "Rank-protected"], other: ["其他超期", "Other stale"],
};
const VERIFY = {verified: ["已验证", "Verified"], inferred: ["推断", "Inferred"], unverified: ["待验证", "Unverified"]};
const state = {
    tab: "overview", locale: "zh", queue: "proposals", queues: {proposals: {}, captures: {}},
    filters: {}, graph: {}, debugger: {}, data: null, token: null,
};
let disposeGraph;
let inspectorRequest = 0;
let inspectorItem;
let dirtyEditor;
let loading = false;
const pendingNotes = new Map();

export function filterRows(rows, filters) {
    const {search, ...properties} = filters;
    const term = (search ?? "").trim().toLocaleLowerCase();
    return rows.filter(row => Object.entries(properties).every(([key, expected]) => !expected || row[key] === expected)
        && (!term || [row.title, row.id, row.path, row.summary, row.topic_key].some(value =>
            String(value ?? "").toLocaleLowerCase().includes(term))));
}

export function approvalEntries(selected, available) {
    const items = available.filter(item => selected.has(item.proposal_key) && item.tier === "L1");
    if (items.length !== selected.size || items.some(item => !/^[a-f0-9]{64}$/.test(item.revision))) return [];
    return items.map(item => ({id: item.proposal_key, revision: item.revision, title: item.title}));
}

const $ = id => document.getElementById(id);
const t = (zh, en) => state.locale === "en" ? en : zh;
const localized = (mapping, key) => mapping[key] ? t(...mapping[key]) : key;
const string = value => value == null || value === "" ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value);
const unique = (rows, key) => [...new Set(rows.map(item => item[key]).filter(Boolean))].sort();
const fmt = value => Number(value ?? 0).toLocaleString(state.locale === "en" ? "en" : "zh-CN");
const pct = value => value == null ? "—" : (value * 100).toFixed(1) + "%";
const noteKey = item => item.type === "episode" ? item.id : item.path ?? item.key ?? item.id;

export function el(tag, text = "", className = "") {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = String(text ?? "");
    return node;
}

function button(text, callback, className = "") {
    const node = el("button", text, className);
    node.type = "button";
    node.addEventListener("click", async event => {
        try { await callback(event); }
        catch (error) { notify(error.message, true); }
    });
    return node;
}

function field(label, control, className = "") {
    const node = el("label", "", "field" + (className ? " " + className : ""));
    node.append(el("span", label, "field-label"), control);
    return node;
}

function input(type, value = "") {
    const node = el("input");
    node.type = type;
    node.value = value ?? "";
    return node;
}

function select(options, current = "", blank) {
    const node = el("select");
    if (blank !== undefined) options = [["", blank], ...options];
    for (const item of options) {
        const [value, label] = Array.isArray(item) ? item : [item, item];
        const option = el("option", label);
        option.value = value;
        node.append(option);
    }
    node.value = current;
    return node;
}

function textarea(value = "", rows = 5) {
    const node = el("textarea");
    node.value = value ?? "";
    node.rows = rows;
    return node;
}

function badge(text, tone = "") {
    return el("span", text, "badge " + tone);
}

function empty(parent, text = t("暂无条目。", "No items.")) {
    parent.append(el("p", text, "empty"));
}

function section(title, container, className = "") {
    const node = el("section", "", "section " + className);
    if (title) node.append(el("h2", title));
    if (container) container.append(node);
    return node;
}

function addActions(parent, ...buttons) {
    const actions = el("div", "", "actions");
    actions.append(...buttons);
    parent.append(actions);
    return actions;
}

function details(values) {
    const list = el("dl", "", "details");
    for (const [name, value] of values) {
        list.append(el("dt", name), el("dd", string(value)));
    }
    return list;
}

function table(parent, headers, rows) {
    if (!rows.length) return empty(parent);
    const wrap = el("div", "", "scroll-table");
    const result = el("table");
    const head = result.createTHead().insertRow();
    for (const header of headers) {
        const column = el("th", header);
        column.scope = "col";
        head.append(column);
    }
    const body = result.createTBody();
    for (const row of rows) {
        const line = body.insertRow();
        for (const value of row) {
            const cell = line.insertCell();
            if (value instanceof Node) cell.append(value);
            else cell.textContent = string(value);
        }
    }
    wrap.append(result);
    parent.append(wrap);
}

function link(item) {
    return button(item.title ?? item.id ?? item.path, event => inspect(item, event.currentTarget), "note-link");
}

function confirmationText(item) {
    return [item.tier, item.title, item.proposal_key ?? item.id].filter(Boolean).join(" · ");
}

function decorate(item) {
    const row = el("div", "", "badges");
    for (const value of [item.type, item.project, item.sensitivity, item.status, item.tier].filter(Boolean)) {
        row.append(badge(value, value === "L3" ? "risk" : ""));
    }
    return row;
}

export function previewMarkdown(markdown) {
    const root = el("div", "", "markdown");
    let code = null;
    let list = null;
    for (const line of String(markdown ?? "").split("\n")) {
        if (/^ *(\x60{3,}|~{3,})/.test(line)) {
            if (code) code = null;
            else {
                code = el("pre");
                root.append(code);
            }
            list = null;
            continue;
        }
        if (code) {
            code.append(document.createTextNode(line + "\n"));
            continue;
        }
        const heading = line.match(/^#{1,6}\s+(.+)$/);
        const bullet = line.match(/^\s*[-*+]\s+(.+)$/);
        if (bullet) {
            if (!list) {
                list = el("ul");
                root.append(list);
            }
            list.append(el("li", bullet[1]));
        } else {
            list = null;
            if (heading) root.append(el("h3", heading[1]));
            else if (line.startsWith("> ")) root.append(el("blockquote", line.slice(2)));
            else if (line.trim()) root.append(el("p", line));
        }
    }
    return root;
}

async function api(path, payload) {
    const headers = payload === undefined ? {} : {"Content-Type": "application/json", "X-AMH-Token": state.token ?? ""};
    const response = await fetch(path, {
        method: payload === undefined ? "GET" : "POST", headers,
        body: payload === undefined ? undefined : JSON.stringify(payload),
        credentials: "same-origin", cache: "no-store",
    });
    const data = await response.json();
    if (!response.ok) {
        const error = new Error(data.error ?? data.message ?? String(response.status));
        error.status = response.status;
        error.data = data;
        throw error;
    }
    return data;
}

function fetchNote(item) {
    const query = new URLSearchParams({id: noteKey(item)});
    if (item.layer === "team") query.set("layer", "team");
    const path = "/api/note?" + query;
    if (!pendingNotes.has(path)) {
        const request = api(path).finally(() => {
            if (pendingNotes.get(path) === request) pendingNotes.delete(path);
        });
        pendingNotes.set(path, request);
    }
    return pendingNotes.get(path);
}

function notify(message, error = false) {
    if (message?.name === "AbortError") return;
    const panel = $("notice");
    panel.hidden = !message;
    panel.className = "banner" + (error ? " error" : "");
    panel.textContent = message ?? "";
}

function ask(title, {description, items, content, fields = [], action, danger = false} = {}) {
    const dialog = $("confirm-dialog");
    if (dialog.open) return Promise.resolve(null);
    dialog.replaceChildren();
    dialog.returnValue = "";
    const heading = el("h2", title);
    heading.id = "confirm-title";
    dialog.setAttribute("aria-labelledby", heading.id);
    const form = el("form", "", "stack");
    form.append(heading);
    if (description) form.append(el("p", description));
    if (items?.length) {
        const list = el("ul", "", "dialog-list");
        for (const item of items) list.append(el("li", item));
        form.append(list);
    }
    if (content) form.append(content);
    for (const [key, label, control] of fields) {
        control.name = key;
        form.append(field(label, control));
    }
    const cancel = button(t("取消", "Cancel"), () => dialog.close("cancel"));
    const submit = el("button", action ?? t("确认", "Confirm"), danger ? "danger" : "primary");
    submit.type = "submit";
    addActions(form, cancel, submit);
    dialog.append(form);
    return new Promise(resolve => {
        let result = null;
        form.addEventListener("submit", event => {
            event.preventDefault();
            result = Object.fromEntries(new FormData(form));
            dialog.close("confirmed");
        });
        dialog.addEventListener("close", () => resolve(result), {once: true});
        dialog.showModal();
        if (!fields.length) cancel.focus();
    });
}

function required(control) {
    control.required = true;
    return control;
}

const ui = {el, t, input, select, textarea, field, badge, button, empty, ask, api};

function openPage(tab, options = {}) {
    if (tab === "studio") tab = "review";
    if (!TABS.some(([id]) => id === tab)) return;
    state.tab = tab;
    if (options.queue) state.queue = options.queue;
    if (options.allConflicts) state.filters.conflicts = "all";
    if (options.filters) Object.assign(state.queues[state.queue], options.filters);
    if (options.focus) Object.assign(state.graph, {focus: options.focus, search: "", mode: "network"});
    if (location.hash !== "#" + tab) history.replaceState(null, "", "#" + tab);
    $("navigation").dataset.open = "false";
    $("menu-toggle").setAttribute("aria-expanded", "false");
    render();
    $("view").focus({preventScroll: true});
    window.scrollTo(0, 0);
}

async function refresh(message) {
    if (loading) return;
    loading = true;
    $("refresh").disabled = true;
    $("view").setAttribute("aria-busy", "true");
    try {
        const data = await api("/api/bootstrap");
        state.token = data.csrf_token;
        delete data.csrf_token;
        state.data = data;
        pendingNotes.clear();
        notify(message);
        render();
    } catch (error) {
        if (error.name === "AbortError") return;
        if (error.data?.code === "session_required") {
            const host = location.hostname.replace(/^\[|\]$/g, "");
            const command = `./bin/agent-memory-cli ui --reopen --host ${host} --port ${location.port}`;
            const panel = state.data ? $("notice") : $("view");
            panel.hidden = false;
            panel.replaceChildren(el(state.data ? "strong" : "h1", t("请先打开本机控制台会话", "Open a local console session")),
                el("p", t("在终端进入安装目录并运行以下命令，然后即可刷新所选页面。",
                    "Run this from the installation directory in Terminal, then refresh the page.")), el("pre", command));
            return;
        }
        notify(error.message, true);
    } finally {
        loading = false;
        $("refresh").disabled = false;
        $("view").setAttribute("aria-busy", "false");
    }
}

function nav() {
    const navigation = $("navigation");
    const conflictShortcut = $("conflict-shortcut");
    const conflictCount = state.data?.action_summary.conflicts_count;
    conflictShortcut.disabled = conflictCount === undefined;
    $("conflict-count").textContent = conflictCount ?? "";
    navigation.replaceChildren();
    for (const [id, icon, zh, en] of TABS) {
        if (GROUPS[id]) navigation.append(el("div", t(...GROUPS[id]), "nav-group"));
        const node = button("", () => openPage(id), "nav-button");
        const symbol = el("span", icon, "nav-icon");
        symbol.setAttribute("aria-hidden", "true");
        node.append(symbol, el("span", t(zh, en)));
        node.dataset.tab = id;
        if (id === state.tab) node.setAttribute("aria-current", "page");
        const count = id === "review" ? state.data?.counts.proposals + state.data?.counts.captures :
            id === "dreaming" ? state.data?.dreaming?.count :
            id === "conflicts" ? state.data?.conflicts.length : 0;
        if (count) node.append(el("span", count, "nav-count"));
        navigation.append(node);
    }
    const currentTab = TABS.find(([id]) => id === state.tab) ?? TABS[0];
    $("refresh").textContent = t("↻ 刷新", "↻ Refresh");
    $("search-notes").textContent = t("⌘K 查找记忆", "⌘K Find");
    $("search-notes").disabled = !state.data;
    $("locale").textContent = t("EN", "中文");
    $("theme").textContent = document.documentElement.dataset.theme === "dark" ? t("☀ 浅色", "☀ Light") : t("☾ 深色", "☾ Dark");
    $("workspace-title").textContent = "Agent Memory Hub / " + t(currentTab[2], currentTab[3]);
    $("connection-label").textContent = t("127.0.0.1 · 仅本机受控访问", "127.0.0.1 · Local Vault Only");
    const status = $("emergency-state");
    status.replaceChildren();
    if (state.data) status.append(badge(state.data.emergency.mode, state.data.emergency.mode === "normal" ? "good" : "risk"));
}

function render() {
    disposeGraph?.();
    disposeGraph = null;
    nav();
    if (!state.data) return;
    const main = $("view");
    const [, , zh, en] = TABS.find(([id]) => id === state.tab);
    const heading = el("div", "", "page-heading");
    heading.append(el("h1", t(zh, en)));
    main.replaceChildren(heading);
    if (state.data.section_errors?.[state.tab] && state.tab !== "workboard") {
        main.append(el("p", t("此页面暂时无法读取。请点击「刷新」重试。", "This page is unavailable. Select Refresh to retry."), "banner error"));
        return;
    }
    try {
        pages[state.tab](main, state.data, heading);
    } catch (error) {
        main.replaceChildren(heading, el("p", t("此页面暂时无法显示。请点击「刷新」重试。",
            "This page could not be displayed. Select Refresh to retry."), "banner error"));
        console.error("Console page rendering failed", state.tab, error.name);
    }
}

function chart(parent, values, clicked) {
    const entries = Object.entries(values);
    const maximum = Math.max(1, ...entries.map(([, count]) => Number(count) || 0));
    for (const [key, count] of entries) {
        const row = el("div", "", "chart-row");
        const track = el("div", "", "meter-track");
        const fill = el("div", "", "meter-fill");
        const ratio = Math.max(0, Math.min(100, ((Number(count) || 0) / maximum) * 100));
        fill.style.width = "0%";
        track.setAttribute("role", "meter");
        track.setAttribute("aria-label", key);
        track.setAttribute("aria-valuenow", String(count));
        track.setAttribute("aria-valuemax", String(maximum));
        track.append(fill);
        row.append(clicked ? button(key, () => clicked(key), "note-link") : el("span", key), track, el("span", fmt(count), "chart-val"));
        parent.append(row);
        if (typeof requestAnimationFrame === "function") {
            requestAnimationFrame(() => { fill.style.width = ratio.toFixed(1) + "%"; });
        } else {
            fill.style.width = ratio.toFixed(1) + "%";
        }
    }
    if (!entries.length) empty(parent);
}

function gauge(label, value, note, tone, callback) {
    const node = callback ? button("", callback, "gauge " + tone) : el("div", "", "gauge " + tone);
    node.append(el("span", label), el("strong", value), el("small", note, "muted"));
    return node;
}

function overview(main, data, heading) {
    const {counts, action_summary: actions, diagnostics, emergency, telemetry} = data;
    heading.append(button(t("◎ 打开交互知识图谱", "◎ Open Knowledge Graph"), () => openPage("graph"), "primary"));
    if (emergency.mode !== "normal" || emergency.reason) {
        const banner = el("div", "", "banner error");
        banner.append(el("strong", t("紧急制动模式", "Emergency mode") + " · " + emergency.mode));
        if (emergency.reason) banner.append(el("p", emergency.reason));
        main.append(banner);
    }
    const gauges = el("div", "", "grid four");
    gauges.append(
        gauge(t("L3 待审", "L3 pending"), fmt(actions.pending_by_tier.L3),
            t("全部提案 ", "All proposals ") + counts.proposals, "risk",
            () => openPage("review", {queue: "proposals", filters: {tier: "L3", search: "", project: ""}})),
        gauge(t("待裁决记忆", "Active conflicts"), fmt(actions.conflicts_count), t("待人工裁决", "Awaiting resolution"),
            "warn", () => openPage("conflicts")),
        gauge(t("超期 / 标记", "Stale / flagged"), counts.stale + " / " + counts.flagged, t("健康巡检", "Health checks"),
            "warn", () => openPage("health")),
        gauge(t("正式记忆健康", "Canonical memory health"), counts.active ? pct((counts.active - counts.flagged) / counts.active) : "—",
            t("正式记忆 ", "Active memories ") + counts.active, "good", () => openPage("active")),
    );
    main.append(gauges);
    const queues = section(t("待处理队列", "Work queues"), main);
    const queueCards = el("div", "", "grid three");
    for (const [title, items, tab, queue] of [
        [t("近期提案", "Pending proposals"), data.proposals.slice().sort((a, b) => b.tier.localeCompare(a.tier)), "review", "proposals"],
        [t("采集条目", "Captured items"), data.captures, "review", "captures"],
        [t("待裁决组", "Conflict groups"), data.conflicts, "conflicts", null],
    ]) {
        const card = el("article", "", "card");
        card.append(el("h3", title + " · " + items.length));
        for (const item of items.slice(0, 3)) {
            const row = el("p");
            row.append(button(item.title ?? conflictTitle(item), () => {
                if (queue) state.queues[queue] = {selected: item.path};
                openPage(tab, {queue, allConflicts: !queue});
                if (!queue) document.getElementById("conflict-" + item.id)?.scrollIntoView();
            }, "note-link"));
            if (item.tier) row.append(" ", badge(item.tier, item.tier === "L3" ? "risk" : ""));
            card.append(row);
        }
        if (!items.length) empty(card);
        card.append(button(t("查看队列", "Open queue"), () => openPage(tab, {queue})));
        queueCards.append(card);
    }
    queues.append(queueCards);
    const charts = el("div", "", "grid three");
    chart(section(t("记忆分层", "Memory layers"), charts), {
        [t("正式", "Canonical")]: counts.active, [t("待审", "Proposed")]: counts.proposals,
        [t("采集", "Captured")]: counts.captures, [t("来源", "Sources")]: telemetry.source_notes,
    });
    chart(section(t("Agent 召回流量", "Agent recall traffic"), charts), telemetry.packs_by_agent);
    chart(section(t("验证反馈", "Verification feedback"), charts), {
        [t("有用", "Helpful")]: diagnostics.feedback_counts?.helpful ?? 0,
        [t("误导", "Misleading")]: diagnostics.feedback_counts?.misleading ?? 0,
        [t("实测验证", "Verified")]: diagnostics.feedback_counts?.verified ?? 0,
    });
    main.append(charts);
}

function review(main, data) {
    const settings = state.queues[state.queue];
    const isProposal = state.queue === "proposals";
    const items = state.data[state.queue];
    const selection = settings.batch ??= new Set();
    for (const id of selection) if (!data.proposals.some(item => item.proposal_key === id && item.tier === "L1")) selection.delete(id);
    const tabs = el("div", "", "page-heading");
    const seg = el("div", "", "segmented");
    for (const [key, name] of [["proposals", t("提案队列", "Proposals")], ["captures", t("采集收件箱", "Captures")]]) {
        const tab = button(name + " · " + data[key].length, () => openPage("review", {queue: key}),
            key === state.queue ? "selected" : "");
        tab.setAttribute("aria-pressed", String(key === state.queue));
        seg.append(tab);
    }
    tabs.append(seg);
    const batch = button(t("批量批准所选 L1", "Batch approve selected L1"), async () => {
        const confirmed = approvalEntries(selection, data.proposals);
        if (!confirmed.length) throw new Error(t("请选择仍有效的 L1 提案。", "Select current L1 proposals."));
        if (!await ask(t("确认批量批准", "Confirm batch approval"), {
            description: t("系统只批准下列精确版本。相似性重判可能跳过个别提案。",
                "Approval is limited to the exact revisions listed. Similarity checks can skip individual entries."),
            items: confirmed.map(item => item.title + " · " + item.id),
            action: t("批准清单", "Approve listed items"), danger: true,
        })) return;
        const result = await api("/api/proposals/action", {action: "batch-approve", entries: confirmed, confirmed: true});
        selection.clear();
        await refresh(t("已批准 ", "Approved ") + result.count + (result.skipped.length
            ? "\n" + result.skipped.map(item => item.id + " · " + item.reason).join("\n") : ""));
    }, "primary");
    if (isProposal) tabs.append(batch);
    main.append(tabs);
    const toolbar = el("div", "", "toolbar");
    const split = el("div", "", "split");
    const queue = section("", split, "queue");
    const detail = section("", split, "stack");
    main.append(toolbar, split);
    const rows = isProposal ? items : items.map(item => ({...item, tier: item.tier ?? "L3"}));
    let detailRequest = 0;
    filters(toolbar, settings, [
        ["search", t("搜索", "Search")], ["tier", t("风险等级", "Risk tier"), ["L1", "L2", "L3"]],
        ["project", t("项目", "Project"), unique(rows, "project")],
    ], showQueue);
    showQueue();

    function showQueue() {
        const visible = filterRows(rows, {search: settings.search, tier: settings.tier, project: settings.project});
        if (!visible.some(item => item.path === settings.selected)) settings.selected = visible[0]?.path;
        const scroll = queue.scrollTop;
        queue.replaceChildren();
        for (const item of visible) {
            const line = el("div", "", "review-queue-line");
            const row = button("", () => {
                settings.selected = item.path;
                showQueue();
                queue.querySelector(".selected")?.focus();
            }, "queue-item" + (item.path === settings.selected ? " selected" : ""));
            row.append(el("strong", item.title), el("small", [item.tier, item.project, item.sensitivity].filter(Boolean).join(" · "), "muted"));
            if (item.path === settings.selected) row.setAttribute("aria-current", "true");
            if (isProposal && item.tier === "L1") {
                const choose = input("checkbox");
                choose.checked = selection.has(item.proposal_key);
                choose.setAttribute("aria-label", t("纳入批处理", "Select for batch") + " · " + item.title);
                choose.addEventListener("change", () => {
                    if (choose.checked) selection.add(item.proposal_key);
                    else selection.delete(item.proposal_key);
                    batch.disabled = !selection.size;
                });
                line.append(choose);
            }
            line.append(row);
            queue.append(line);
        }
        if (!visible.length) empty(queue, t("没有匹配的待审条目。", "No matching review items."));
        queue.scrollTop = scroll;
        batch.disabled = !selection.size;
        showDetail(visible.find(item => item.path === settings.selected));
    }

    async function showDetail(item) {
        const request = ++detailRequest;
        detail.replaceChildren();
        if (!item) return empty(detail);
        detail.append(el("h2", item.title), decorate(item));
        if (item.tier === "L3") detail.append(el("div", t("高风险 · 请先检查根证据与写入目标。", "High risk · Review root evidence and the destination."), "banner warn"));
        if (item.approval_target) detail.append(el("p", t("批准目标", "Approval target") + " · " + item.approval_target));
        if (item.similar?.length) {
            const related = el("div", "", "banner warn stack");
            related.append(el("strong", t("相似记忆", "Similar memories")));
            for (const memory of item.similar) {
                const row = el("p");
                row.append(link(memory));
                related.append(row);
            }
            detail.append(related);
        }
        const evidence = el("div", "", "stack");
        evidence.append(el("h3", t("根证据", "Root evidence")));
        for (const source of item.evidence ?? []) {
            const row = el("p");
            if (source.path) row.append(link(source));
            else row.textContent = source.title + " · " + t("未解析为本地笔记", "No local note resolved");
            evidence.append(row);
        }
        if (!item.evidence?.length) empty(evidence, t("没有已解析证据。", "No evidence resolved."));
        detail.append(evidence);
        const content = el("div", t("正在读取原文…", "Loading source…"), "muted");
        detail.append(content);
        try {
            const note = await fetchNote(item);
            if (request !== detailRequest || !detail.isConnected) return;
            content.replaceChildren(previewMarkdown(note.body));
            const actions = addActions(detail, button(t("打开检查器", "Open Inspector"), event => inspect(item, event.currentTarget)));
            if (note.studio) actions.append(button(t("AI 协同修订", "AI co-author"), () => studio(item,
                isProposal ? undefined : "promote-capture")));
            if (isProposal && item.revision === note.sha256) {
                actions.append(
                    button(t("批准", "Approve"), () => reviewAction(item, note, "approve"), item.tier === "L3" ? "danger" : "primary"),
                    button(t("驳回", "Reject"), () => reviewAction(item, note, "reject"), "danger"),
                );
            } else if (isProposal) {
                actions.append(button(t("版本已变化，刷新队列", "Revision changed, refresh queue"), () => refresh()));
            }
        } catch (error) {
            if (error.name !== "AbortError" && request === detailRequest && detail.isConnected) content.textContent = error.message;
        }
    }
}

async function reviewAction(item, note, action) {
    const approves = action === "approve";
    const reason = required(textarea("", 3));
    reason.maxLength = 2000;
    const response = await ask(approves ? t("确认批准此版本", "Confirm exact approval") : t("确认驳回", "Confirm rejection"), {
        description: approves ? t("批准会将这一精确版本归档到正式记忆。", "Approval files this exact revision in canonical memory.") : "",
        items: [confirmationText(item), item.approval_target].filter(Boolean),
        fields: approves ? [] : [["reason", t("驳回理由", "Reason"), reason]],
        action: approves ? t("批准并归档", "Approve and file") : t("驳回提案", "Reject proposal"), danger: true,
    });
    if (!response) return;
    await api("/api/proposals/action", {action, id: item.proposal_key, revision: note.sha256, ...response});
    await refresh(approves ? t("已批准并归档。", "Proposal approved and filed.") : t("提案已驳回。", "Proposal rejected."));
}

function filters(toolbar, settings, definitions, changed) {
    const controls = new Map();
    for (const [key, label, values] of definitions) {
        const node = values ? select(values, settings[key], t("全部", "All")) : input("search", settings[key] ?? "");
        node.addEventListener(values ? "change" : "input", () => {
            settings[key] = node.value;
            changed();
        });
        controls.set(key, node);
        toolbar.append(field(label, node, values ? "" : "search"));
    }
    toolbar.append(button(t("清除筛选", "Clear filters"), () => {
        for (const [key, node] of controls) settings[key] = node.value = "";
        changed();
    }));
}

function ageGroup(days) {
    if (days == null) return "unknown";
    if (days <= 30) return AGES[0];
    if (days <= 90) return AGES[1];
    if (days <= 180) return AGES[2];
    return AGES[3];
}

function health(main, data, heading) {
    const diagnostics = data.diagnostics;
    heading.append(button(t("预览续期", "Preview renewals"), renew, "primary"));
    const metrics = el("div", "", "grid three");
    metrics.append(
        gauge(t("误导反馈率", "Misleading feedback rate"),
            diagnostics.feedback_counts?.helpful || diagnostics.feedback_counts?.misleading
            ? pct(diagnostics.misleading_recall_rate) : "—",
        t("有用与误导反馈", "Helpful and misleading feedback"), "warn"),
        gauge(t("近 30 天生命周期改动率", "30-day lifecycle churn"), pct(diagnostics.churn_rate_30d),
            fmt(diagnostics.churn_count_30d) + t(" 条替代、撤回或驳回", " replacements, recalls or rejections"), ""),
        gauge(t("默认包暂停注入", "Default pack suppressions"), fmt(diagnostics.auto_suppressed_from_pack?.length),
            t("按需搜索仍可用", "Available in on-demand search"), "good"),
    );
    main.append(metrics);
    const active = data.active_memories.filter(item => item.layer === "personal");
    const charts = el("div", "", "grid");
    const agePanel = section(t("记忆年龄", "Memory age"), charts);
    const verifyPanel = section(t("验证情况", "Verification status"), charts);
    const facet = section(t("年龄与验证明细", "Age and verification details"));
    const ageLabel = key => key === "unknown" ? t("未知", "Unknown") : key + t(" 天", " days");
    const ages = Object.fromEntries(AGES.map(key => [ageLabel(key), active.filter(item => ageGroup(item.age_days) === key).length]));
    const verification = Object.fromEntries(Object.keys(VERIFY).map(key => [
        localized(VERIFY, key), active.filter(item => item.verification === key).length,
    ]));
    const results = el("div");
    const filtersRow = el("div", "", "toolbar");
    const selectedAge = select(AGES.map(key => [key, ageLabel(key)]), "", t("全部年龄", "All ages"));
    const selectedVerification = select(Object.keys(VERIFY).map(key => [key, localized(VERIFY, key)]), "", t("全部验证状态", "All verification states"));
    function drill() {
        results.replaceChildren();
        const matches = active.filter(item => (!selectedAge.value || ageGroup(item.age_days) === selectedAge.value)
            && (!selectedVerification.value || item.verification === selectedVerification.value));
        table(results, [t("记忆", "Memory"), t("年龄", "Age"), t("验证", "Verification")],
            matches.map(item => [link(item), item.age_days ?? "—", localized(VERIFY, item.verification)]));
    }
    selectedAge.addEventListener("change", drill);
    selectedVerification.addEventListener("change", drill);
    chart(agePanel, ages, label => { selectedAge.value = AGES.find(key => ageLabel(key) === label); drill(); });
    chart(verifyPanel, verification, label => {
        selectedVerification.value = Object.keys(VERIFY).find(key => localized(VERIFY, key) === label);
        drill();
    });
    filtersRow.append(field(t("年龄", "Age"), selectedAge), field(t("验证", "Verification"), selectedVerification));
    facet.append(filtersRow, results);
    drill();
    main.append(charts, facet);
    const stale = section(t("超期巡检", "Stale review"), main);
    const groups = el("div", "", "grid three");
    for (const [key, names] of Object.entries(STALE)) {
        const panel = el("div", "", "card");
        const notes = active.filter(item => item.stale_warning && item.stale_group === key);
        panel.append(el("h3", t(...names) + " · " + notes.length));
        for (const note of notes) {
            const row = el("p");
            row.append(link(note), " · " + note.stale_warning.days_since + t(" 天", " days"));
            panel.append(row);
        }
        if (!notes.length) empty(panel);
        groups.append(panel);
    }
    stale.append(groups);
    const suppressed = section(t("默认包注入管理", "Default pack injections"), main, "stack");
    for (const item of diagnostics.auto_suppressed_from_pack ?? []) {
        const line = el("div", "", "card");
        line.append(link(item), el("p", state.locale === "zh" ? item.explanation : Object.keys(item.reasons).join(", ")));
        addActions(line, button(t("恢复默认注入", "Restore injection"), () => toggleInjection(item, true)));
        suppressed.append(line);
    }
    for (const item of active.filter(item => item.pack_pin)) {
        const line = el("div", "", "card");
        line.append(link(item), " ", badge(t("注入已固定", "Pinned inclusion"), "good"));
        addActions(line, button(t("恢复自动判定", "Restore automatic evaluation"), () => toggleInjection(item, false)));
        suppressed.append(line);
    }
    if (suppressed.children.length === 1) empty(suppressed);
    const evidence = section(t("反馈证据与 Episode 归因", "Feedback evidence and episode attribution"), main);
    addActions(evidence, button(t("预览 Episode 归因", "Preview episode attribution"), reviewEpisodes));
    table(evidence, [t("条目", "Memory"), t("信号", "Signal"), t("证据", "Evidence"), t("时间", "Time")],
        (diagnostics.evidence_stories ?? []).map(item => [
            link(item), [item.verdict, item.signal_source, item.agent].filter(Boolean).join(" · "), item.evidence, item.created_at,
        ]));
}

async function reviewEpisodes() {
    const endpoint = "/api/hygiene";
    const preview = await api(endpoint, {action: "episode-preview"});
    if (!preview.candidates.length) return notify(t("当前没有可归因的新反馈。", "No new feedback qualifies for attribution."));
    const list = preview.candidates.map(item => [item.memory_id, item.verdict, item.evidence].join(" · "));
    if (!await ask(t("确认记录 Episode 反馈", "Confirm episode feedback"), {
        items: list, action: t("写入反馈", "Record feedback"),
    })) return;
    await api(endpoint, {action: "episode-apply", preview_revision: preview.preview_revision});
    await refresh(t("Episode 反馈已记录。", "Episode feedback recorded."));
}

async function renew() {
    const result = await api("/api/hygiene", {action: "renew-preview"});
    if (!result.eligible.length) return notify(t("当前没有符合条件的续期条目。", "No entries qualify for renewal."));
    if (!await ask(t("确认续期", "Confirm renewal"), {
        description: t("将核对本次预览的候选版本后更新验证日期。", "Validation dates will update after checking the reviewed candidate revisions."),
        items: result.eligible.map(item => item.id + " · " + item.path),
        action: t("应用续期", "Apply renewal"),
    })) return;
    const updated = await api("/api/hygiene", {action: "renew-apply", preview_revision: result.preview_revision});
    await refresh(t("已续期 ", "Renewed ") + updated.updated_paths.length);
}

async function toggleInjection(item, enabled) {
    if (!await ask(enabled ? t("恢复默认注入", "Restore default injection") : t("恢复自动判定", "Restore automatic evaluation"), {
        items: [item.title ?? item.id],
    })) return;
    await api("/api/hygiene", {action: enabled ? "restore-injection" : "reset-injection", id: noteKey(item)});
    await refresh(t("默认包注入设置已更新。", "Default pack inclusion updated."));
}

function renderDebugger(main, data) {
    const saved = state.debugger;
    const panel = section("", main);
    const form = el("form", "", "form");
    const toolbar = el("div", "", "grid four");
    const agent = select(data.agents.map(item => item.id), saved.agent ?? data.agents[0]?.id);
    const project = input("text", saved.project);
    const cap = select(data.server.sensitivities.filter(level => level !== "secret"), saved.delegation_sensitivity ?? "", t("无委托对比", "No delegation comparison"));
    const budget = input("number", saved.budget ?? 6000);
    budget.min = 1;
    budget.max = 12000;
    const task = required(textarea(saved.task, 3));
    const submit = el("button", t("模拟召回", "Simulate recall"), "primary");
    const results = el("div", "", "grid");
    submit.type = "submit";
    toolbar.append(field("Agent", agent), field(t("项目", "Project"), project), field(t("Token 预算", "Token budget"), budget),
        field(t("委托敏感度上限", "Delegated sensitivity cap"), cap));
    form.append(toolbar, field(t("任务", "Task"), task), submit);
    panel.append(form);
    main.append(results);

    function showPack(title, pack) {
        const box = section(title, results, "stack");
        box.append(badge(fmt(pack.estimated_tokens) + " / " + fmt(pack.budget_tokens) + " tokens", "good"));
        const selected = el("div", "", "badges");
        for (const id of pack.source_ids) {
            const candidate = data.active_memories.find(item => item.id === id);
            selected.append(candidate ? link(candidate) : badge(id));
        }
        box.append(selected);
        const counters = Object.fromEntries(Object.entries(FILTERED).map(([key, value]) => [
            t(...value), pack.filtered_summary?.[key] ?? 0,
        ]));
        chart(box, counters);
        const explanations = el("details");
        explanations.append(el("summary", t("查看选择与过滤原因", "Selection and filter details")));
        table(explanations, [t("条目", "Item"), t("段落", "Section"), t("原因", "Reason")],
            (pack.filtered_items ?? []).map(item => [item.id, item.section, item.reason]));
        for (const item of pack.explanations ?? []) {
            explanations.append(el("pre", JSON.stringify(item, null, 2), "markdown"));
        }
        box.append(explanations);
        const content = el("details");
        content.append(el("summary", t("完整召回包", "Complete context pack")), el("pre", pack.content, "markdown"));
        box.append(content);
    }

    function draw() {
        results.replaceChildren();
        if (!saved.result) return;
        showPack(t("完整 Agent 权限包", "Full Agent Pack"), saved.result.full);
        if (saved.result.delegated) showPack(t("受限委托包", "Delegated Pack"), saved.result.delegated);
    }
    form.addEventListener("submit", async event => {
        event.preventDefault();
        submit.disabled = true;
        const values = {agent: agent.value, project: project.value.trim(), budget: Number(budget.value), task: task.value,
            delegation_sensitivity: cap.value};
        try {
            saved.result = await api("/api/simulate-pack", values);
            Object.assign(saved, values);
            draw();
        } catch (error) {
            notify(error.message, true);
        } finally {
            submit.disabled = false;
        }
    });
    draw();
}

const CONFLICT_TYPES = {
    all: "全部", policy_conflict: "策略冲突", stale_fact: "事实过期",
    active_overlap: "正式卡重叠", inbox_redundant: "待审冗余",
};

function conflictTitle(group) {
    return group.topic_key ?? group.items[0]?.title ?? CONFLICT_TYPES[group.type];
}

function conflicts(main, data, heading) {
    const selected = state.filters.conflicts ?? "all";
    const counts = data.action_summary.conflicts_by_type ?? {};
    heading.append(el("span", `${data.conflicts.length} 组待裁决`, "conflict-count"));
    const filters = el("div", "", "conflict-filters");
    filters.setAttribute("role", "group");
    filters.setAttribute("aria-label", "按冲突类型筛选");
    for (const [type, label] of Object.entries(CONFLICT_TYPES)) {
        const count = type === "all" ? data.conflicts.length : counts[type] ?? 0;
        const choice = button("", () => {
            state.filters.conflicts = type;
            render();
            $("view").querySelector('.conflict-filters [aria-pressed="true"]')?.focus();
        }, "conflict-filter");
        choice.setAttribute("aria-pressed", String(selected === type));
        choice.append(el("span", label), el("span", count, "conflict-count"));
        filters.append(choice);
    }
    main.append(filters);
    const groups = data.conflicts.filter(group => selected === "all" || selected === group.type);
    if (!groups.length) empty(main, "此分类暂无待裁决条目。");
    for (const group of groups) {
        const panel = el("section", "", "section conflict-panel");
        panel.id = "conflict-" + group.id;
        panel.setAttribute("aria-label", CONFLICT_TYPES[group.type] + " · " + conflictTitle(group));
        const header = el("div", "", "conflict-header");
        const signal = el("div", "", "badges");
        const label = badge(CONFLICT_TYPES[group.type], group.type === "policy_conflict" ? "risk" : "warn");
        const title = el("h2", "", "conflict-type");
        title.append(label);
        signal.append(title);
        if (Number.isFinite(group.similarity)) {
            signal.append(el("span", `语义相似度 ${(group.similarity * 100).toFixed(1)}%`, "metadata"));
        }
        header.append(signal);
        if (group.topic_key) header.append(el("p", group.topic_key, "metadata"));
        header.append(el("p", group.evidence_note, "muted"));
        panel.append(header);
        const grid = el("div", "", "conflict-grid");
        const canRetain = ["policy_conflict", "active_overlap"].includes(group.type)
            && group.items.every(item => item.can_retire);
        for (const item of group.items) {
            const card = el("article", "", "conflict-note");
            const itemTitle = el("h3");
            itemTitle.append(link(item));
            card.append(itemTitle, details([
                ["编号", item.id], ["创建时间", item.created_at || "—"],
                ["作用域", {global: "全局", project: "项目", session: "会话"}[item.scope] ?? item.scope],
                ["项目", item.project || "—"], ["状态", item.status === "active" ? "已入库" : "待审"],
            ]));
            if (item.excerpt) {
                const excerpt = el("p", "", "conflict-excerpt");
                excerpt.append(el("mark", item.excerpt.replaceAll("**", "")));
                card.append(excerpt);
            }
            const summary = (item.summary || item.body_preview).replace(/^# [^\n]*\n|^## Summary\s*$/gm, "");
            const preview = previewMarkdown(summary);
            preview.classList.add("conflict-summary");
            card.append(preview);
            if (canRetain) {
                addActions(card, button("保留此卡，替代其余正式卡",
                    () => actOnConflict(group, "retain", item), "primary"));
            }
            if (group.topic_key && group.items.every(peer => peer === item || peer.can_retire)) {
                addActions(card, button("保留此卡，拟定裁决提案", () => resolve(group, item)));
            }
            if (group.type === "inbox_redundant" && (!group.kept_path || group.kept_path === item.path)) {
                addActions(card, button(group.kept_path ? "归档重复待审项" : "保留此条，归档重复项",
                    () => actOnConflict(group, "archive", item), "primary"));
            }
            if (group.type === "stale_fact" && item.can_retire) {
                addActions(card, button("发起修订", () => studio(item), "primary"),
                    button("标记过期", () => actOnConflict(group, "expire"), "danger"));
            }
            grid.append(card);
        }
        panel.append(grid);
        const buttons = [button("确认并存 / 忽略", () => actOnConflict(group, "dismiss"))];
        if (group.topic_key && canRetain) buttons.push(button("合并为裁决提案", () => resolve(group)));
        if (group.items.length > 1) {
            buttons.push(button("比较完整正文", async () => {
                    const peers = await Promise.all(group.items.map(fetchNote));
                    const content = el("div", "", "stack");
                    for (const peer of peers.slice(1)) {
                        content.append(el("h3", peers[0].title + " ↔ " + peer.title), diffView(ui, peers[0].body, peer.body));
                    }
                    await ask("冲突正文差异", {content, action: null});
                }));
        }
        addActions(panel, ...buttons);
        main.append(panel);
    }
}

async function actOnConflict(group, action, chosen) {
    const [label, description, message] = {
        retain: ["确认保留与替代", "保留所选正式卡，其他正式卡标为已被替代，并保留原文及审计记录。", "已记录保留与替代。"],
        archive: ["确认归档重复项", "保留所选条目，将其余待审条目移入归档并保留原文及审计记录。", "已归档重复待审项。"],
        expire: ["确认标记过期", "此卡将退出正式召回，原文及历史记录仍可查看。", "已标记过期。"],
        dismiss: ["确认并存 / 忽略", "记住这组条目的当前内容。条目修改后会重新参与检测。", "已忽略此组。"],
    }[action];
    const reason = required(textarea("", 3));
    reason.maxLength = 2000;
    const values = await ask(label, {
        description, action: label, danger: action !== "dismiss",
        items: group.items.map(item => item.id + " · " + item.title + (item === chosen ? " · 保留" : "")),
        fields: [["reason", "裁决理由", reason]],
    });
    if (!values) return;
    await api("/api/conflicts/action", {
        ...values, action, confirmed: true, group_id: group.id, keep_path: chosen?.path ?? null,
        revisions: Object.fromEntries(group.items.map(item => [item.id, item.revision])),
    });
    await refresh(message);
    if (state.tab === "conflicts") $("view").querySelector('.conflict-filters [aria-pressed="true"]')?.focus();
}

async function resolve(group, selected) {
    const reason = required(textarea("", 3));
    reason.maxLength = 2000;
    const fields = [["reason", t("裁决理由", "Resolution reason"), reason]];
    if (!selected) fields.push(["merge_title", t("合并后标题", "Merged title"), required(input("text", group.topic_key))],
        ["merge_body", t("合并后正文", "Merged body"), required(textarea("", 6))]);
    const values = await ask(t("确认拟定冲突裁决", "Confirm resolution proposal"), {
        description: t("此操作生成待审提案。批准时才应用裁决。",
            "This prepares a pending proposal. Approval applies the resolution."),
        items: group.items.map(item => item.id + " · " + item.title + (item === selected ? t(" · 保留", " · Keep") : "")),
        fields, action: t("创建裁决提案", "Create resolution proposal"), danger: true,
    });
    if (!values) return;
    const result = await api("/api/conflicts/resolve", {
        ...values, topic_key: group.topic_key, scope: group.scope, project: group.project,
        keep: selected?.id ?? null, revisions: Object.fromEntries(group.items.map(item => [item.id, item.revision])),
    });
    state.queues.proposals = {selected: result.path ?? "inbox/proposals/" + result.proposal_id + ".md"};
    openPage("review", {queue: "proposals"});
    await refresh(t("已生成裁决提案。", "Resolution proposal created."));
}

function exposure(main, data) {
    const settings = state.filters.exposure ??= {agent: data.agents[0]?.id ?? ""};
    const current = data.exposure_by_agent[settings.agent] ?? {items: []};
    const roster = el("div", "", "toolbar");
    for (const agent of data.agents) {
        const group = data.exposure_by_agent[agent.id];
        const card = button("", () => {
            settings.agent = agent.id;
            render();
            $("view").querySelector('[aria-pressed="true"]')?.focus();
        }, settings.agent === agent.id ? "card selected" : "card");
        card.setAttribute("aria-pressed", String(settings.agent === agent.id));
        card.append(el("strong", agent.id));
        const counts = el("div", "", "badges");
        for (const key of Object.keys(ACCESS)) counts.append(badge(localized(ACCESS, key) + " " + group[key + "_count"],
            key === "allow" ? "good" : key === "deny" ? "risk" : "warn"));
        card.append(counts);
        roster.append(card);
    }
    main.append(roster);
    const box = section(t("策略明细", "Policy decisions") + " · " + settings.agent, main);
    const controls = el("div", "", "toolbar");
    const body = el("div");
    box.append(controls, body);
    function draw() {
        body.replaceChildren();
        const items = filterRows(current.items, {search: settings.search, access: settings.access, project: settings.project});
        table(body, [t("记忆", "Memory"), t("项目", "Project"), t("敏感度", "Sensitivity"), t("访问", "Access")],
            items.map(item => [link(item), item.project, item.sensitivity, badge(localized(ACCESS, item.access),
                item.access === "allow" ? "good" : item.access === "deny" ? "risk" : "warn")]));
    }
    filters(controls, settings, [["search", t("搜索", "Search")], ["access", t("访问", "Access"),
        Object.keys(ACCESS).map(key => [key, localized(ACCESS, key)])], ["project", t("项目", "Project"), unique(current.items, "project")]], draw);
    draw();
}

function active(main, data, heading) {
    const settings = state.filters.active ??= {};
    const items = data.active_memories.map(item => ({...item, starter: item.pack_id ?? "none"}));
    const toolbar = el("div", "", "toolbar");
    const results = el("div");
    const toggle = button(settings.cards ? t("表格视图", "Table view") : t("卡片视图", "Card view"), () => {
        settings.cards = !settings.cards;
        render();
    });
    heading.append(toggle);
    main.append(toolbar, results);
    if (data.overlay.attached) main.append(el("p", t("团队只读记忆 ", "Read-only team memories ") +
        fmt(data.overlay.team_memory_count) + " · " + t("防火墙拦截 ", "Firewall blocked ") + fmt(data.overlay.team_firewall_blocked), "muted"));
    function actionButtons(item) {
        const actions = el("div", "", "badges");
        if (item.layer !== "personal") return badge(t("只读", "Read-only"));
        actions.append(button("👍 " + t("有用", "Helpful"), () => feedback(item, "helpful")),
            button("👎 " + t("误导", "Misleading"), () => feedback(item, "misleading")));
        if (item.path.startsWith("wiki/")) actions.append(
            button(t("编辑", "Edit"), event => inspect(item, event.currentTarget, true)),
            button(t("撤回", "Recall"), () => recall(item), "danger"));
        return actions;
    }
    function draw() {
        const filtered = filterRows(items, settingsFields());
        results.replaceChildren();
        if (settings.cards) {
            results.className = "grid two";
            for (const item of filtered) {
                const card = el("article", "", "card");
                card.append(link(item), decorate(item), el("p", item.summary ?? "", "muted"), actionButtons(item));
                results.append(card);
            }
            if (!filtered.length) empty(results);
        } else {
            results.className = "section";
            table(results, [t("记忆", "Memory"), t("项目", "Project"), t("类型", "Type"),
                t("敏感度", "Sensitivity"), t("分层", "Layer"), t("操作", "Actions")],
            filtered.map(item => [link(item), item.project, item.type, item.sensitivity, item.layer, actionButtons(item)]));
        }
    }
    function settingsFields() {
        const {cards, ...chosen} = settings;
        return chosen;
    }
    filters(toolbar, settings, [
        ["search", t("搜索", "Search")], ["project", t("项目", "Project"), unique(items, "project")],
        ["type", t("类型", "Type"), unique(items, "type")], ["sensitivity", t("敏感度", "Sensitivity"), unique(items, "sensitivity")],
        ["layer", t("记忆分层", "Layer"), [["personal", t("个人", "Personal")], ["team", t("团队只读", "Team read-only")]]],
        ["starter", "Starter Pack", unique(items, "starter").map(key => [key, key === "none" ? t("无", "None") : key])],
    ], draw);
    draw();
}

async function feedback(item, signal) {
    await api("/api/hygiene", {action: "feedback", id: noteKey(item), signal});
    await refresh(t("反馈已记录。", "Feedback recorded."));
}

async function recall(item) {
    const reason = required(textarea("", 3));
    reason.maxLength = 2000;
    const values = await ask(t("确认撤回正式记忆", "Confirm memory recall"), {
        items: [item.title, item.path].filter(Boolean), fields: [["reason", t("撤回理由", "Recall reason"), reason]],
        action: t("撤回记忆", "Recall memory"), danger: true,
    });
    if (!values) return;
    await api("/api/hygiene", {action: "recall", id: noteKey(item), ...values});
    await refresh(t("记忆已撤回。", "Memory recalled."));
    if (inspectorItem && noteKey(inspectorItem) === noteKey(item)) await inspect(item);
}

function timeline(main, data) {
    const settings = state.filters.timeline ??= {};
    const toolbar = el("div", "", "toolbar");
    const stream = section("", null, "stack");
    main.append(toolbar, stream);
    function draw() {
        stream.replaceChildren();
        const visible = filterRows(data.timeline, settings);
        for (const event of visible) {
            const row = el("article", "", "timeline-row");
            const time = el("time", event.timestamp);
            time.dateTime = event.timestamp;
            const descriptor = el("div", "", "stack");
            descriptor.append(link(event), badge(localized(EVENTS, event.kind)), el("small",
                [event.project, event.detail].filter(Boolean).join(" · "), "muted"));
            row.append(time, descriptor, button(t("定位图谱", "Locate in graph"), () => openPage("graph", {focus: event.path})));
            stream.append(row);
        }
        if (!visible.length) empty(stream);
    }
    filters(toolbar, settings, [["project", t("项目", "Project"), unique(data.timeline, "project")], ["kind", t("事件", "Event"),
        Object.keys(EVENTS).map(key => [key, localized(EVENTS, key)])]], draw);
    draw();
}

function workboard(main, data, heading) {
    const agents = data.agents.map(item => item.id);
    const settings = state.filters.workboard ??= {};
    const agent = select(agents, settings.agent ?? "codex");
    const toolbar = el("div", "", "toolbar");
    toolbar.append(field(t("按 Agent 查看", "View as agent"), agent));
    const board = el("div", "", "grid");
    main.append(toolbar, board);
    heading.append(button(t("发布任务便笺", "Post a task note"), () => editTask(agent.value), "primary"));
    let request = 0;

    function draw(listing) {
        board.replaceChildren();
        if (!listing.tasks.length) empty(board, t("没有有效期内的任务便笺。", "No unexpired task notes."));
        for (const task of listing.tasks) {
            const card = section(task.task_id, board, "stack");
            card.append(badge(task.active_count + t(" 条有效便笺", " active notes"), "good"));
            if (task.denied_count) card.append(badge(task.denied_count + t(" 条无权查看", " hidden by policy"), "warn"));
            for (const entry of task.entries) {
                const item = el("article", "", "card");
                item.append(badge([entry.author_agent, entry.sensitivity, entry.project].filter(Boolean).join(" · ")),
                    previewMarkdown(entry.note ?? entry.summary));
                if (entry.expires_at) item.append(el("small", t("过期时间", "Expires") + " · " + entry.expires_at, "muted"));
                if (entry.author_agent === agent.value && entry.access === "allow") {
                    addActions(item, button(t("更新便笺", "Update note"), () => editTask(agent.value, entry)));
                }
                card.append(item);
            }
            if (task.handoff) {
                const record = task.handoff;
                const box = el("details");
                const expires = Date.parse(record.expires_at);
                box.append(el("summary", t("交接记录", "Handoff record") + " · " + (expires < Date.now()
                    ? t("已过期", "Expired") : record.status ?? t("有效", "Active"))), details([
                    [t("接收方", "Recipient"), record.recipient], [t("到期", "Expires"), record.expires_at],
                    [t("交付版本", "Delivery version"), record.delivery_version], [t("证据哈希", "Evidence hashes"), record.evidence_hashes],
                ]));
                card.append(box);
            }
        }
        if (listing.expired_count) board.append(el("p",
            t("已过期便笺 ", "Expired notes ") + listing.expired_count, "muted"));
    }

    async function change() {
        settings.agent = agent.value;
        const current = ++request;
        try {
            const result = await api("/api/workboard", {action: "list", agent: agent.value});
            if (request === current && board.isConnected) draw(result);
        } catch (error) {
            if (error.name !== "AbortError" && request === current && board.isConnected) {
                board.replaceChildren(el("p", error.message, "banner error"));
            }
        }
    }
    agent.addEventListener("change", change);
    if (agent.value === "codex" && data.workboard) draw(data.workboard);
    else change();
}

async function editTask(agent, entry) {
    const note = required(textarea(entry?.note, 5));
    const fields = [["note", t("便笺内容", "Note"), note]];
    if (!entry) {
        const ttl = input("number", 24);
        ttl.min = 1;
        ttl.max = 72;
        fields.unshift(["task_id", "Task ID", required(input("text"))], ["project", t("项目", "Project"), input("text")]);
        fields.push(["blockers", t("阻塞", "Blockers"), textarea("", 2)], ["next", t("下一步", "Next steps"), textarea("", 2)],
            ["ttl", t("有效期（小时）", "TTL (hours)"), ttl]);
    }
    const values = await ask(entry ? t("更新任务便笺", "Update task note") : t("发布任务便笺", "Post task note"), {
        description: agent, fields, action: t("保存便笺", "Save note"),
    });
    if (!values) return;
    if (entry) {
        await api("/api/workboard", {action: "update", agent, task_id: entry.task_id, entry_id: entry.entry_id,
            expected_updated_at: entry.updated_at ?? entry.created_at, note: values.note});
    } else {
        const text = [values.note, values.blockers && "## " + t("阻塞", "Blockers") + "\n" + values.blockers,
            values.next && "## " + t("下一步", "Next steps") + "\n" + values.next].filter(Boolean).join("\n\n");
        await api("/api/workboard", {action: "post", agent, task_id: values.task_id, project: values.project || null,
            ttl_hours: Number(values.ttl), note: text});
    }
    await refresh(t("任务便笺已保存。", "Task note saved."));
}

async function canCloseInspector() {
    if (!dirtyEditor?.()) return true;
    return !!await ask(t("离开未保存的编辑", "Leave unsaved edits"), {
        description: t("离开会丢弃本次未保存的编辑。", "Leaving will discard the unsaved edits."),
        action: t("丢弃", "Discard"), danger: true,
    });
}

async function closeInspector() {
    if (!await canCloseInspector()) return;
    inspectorRequest++;
    dirtyEditor = null;
    const trigger = inspectorItem?.trigger;
    inspectorItem = null;
    $("inspector").hidden = true;
    if (trigger?.isConnected) trigger.focus();
}

async function inspect(item, trigger, startEditing = false) {
    if (!noteKey(item) || !await canCloseInspector()) return;
    dirtyEditor = null;
    const request = ++inspectorRequest;
    inspectorItem = {...item, trigger};
    const drawer = $("inspector");
    const header = el("header", "", "drawer-header");
    const title = el("h2", item.title ?? t("记忆检查器", "Note Inspector"));
    title.id = "inspector-title";
    title.tabIndex = -1;
    const close = button(t("关闭", "Close"), closeInspector);
    header.append(title, close);
    const body = el("div", t("正在读取…", "Loading…"), "stack");
    drawer.replaceChildren(header, body);
    drawer.hidden = false;
    title.focus({preventScroll: true});
    try {
        const note = await fetchNote(item);
        if (request !== inspectorRequest) return;
        title.textContent = note.title;
        drawInspector(body, item, note, startEditing);
    } catch (error) {
        if (request === inspectorRequest) body.replaceChildren(el("p", error.message, "banner error"));
    }
}

function drawInspector(body, item, note, startEditing) {
    body.replaceChildren(decorate(note), el("p", note.path, "muted"));
    if (item.layer === "team") body.append(badge(t("团队只读", "Team read-only"), "warn"));
    const commands = addActions(body);
    const content = el("div", "", "stack");
    body.append(content);
    function showBody() {
        content.replaceChildren(previewMarkdown(note.body));
        const raw = el("details");
        raw.append(el("summary", t("Markdown 原文", "Raw Markdown")), el("pre", note.markdown, "markdown"));
        content.append(raw);
    }
    showBody();
    if (note.editable) commands.append(button(t("编辑 Markdown", "Edit Markdown"), startEditor));
    if (note.studio) commands.append(button(t("AI 协同修订", "AI co-author"), () => studio(item)));
    if (note.editable) commands.append(button(t("撤回", "Recall"), () => recall(note), "danger"));
    if (note.agent_visibility?.length) {
        const access = section(t("Agent 可见性", "Agent visibility"), body);
        table(access, ["Agent", t("访问", "Access")], note.agent_visibility.map(row => [
            row.agent, badge(localized(ACCESS, row.access), row.access === "allow" ? "good" : row.access === "deny" ? "risk" : "warn"),
        ]));
    }
    const warnings = [...(note.anchor_missing ?? []), ...(note.anchor_invalid ?? [])];
    if (warnings.length) body.append(el("div", t("锚点需要核对", "Anchors need verification") + "\n" +
        warnings.map(string).join("\n"), "banner error"));
    const lineage = note.lineage ?? {};
    const paths = [
        [t("上一个版本", "Predecessor"), lineage.supersedes],
        [t("下一个版本", "Successor"), lineage.superseded_by],
        [t("冲突条目", "Conflicting peers"), note.conflict_with],
        [t("来源", "Source"), lineage.source_path ? [{path: lineage.source_path}] : []],
        [t("归档目标", "Archive destination"), lineage.archive_path ? [{path: lineage.archive_path}] : []],
    ];
    for (const [label, refs] of paths) {
        if (!refs?.length) continue;
        const group = el("div", "", "stack");
        group.append(el("strong", label));
        for (const peer of refs) {
            const row = el("p");
            row.append(link(peer));
            group.append(row);
        }
        body.append(group);
    }
    if (note.frontmatter && Object.keys(note.frontmatter).length) {
        const metadata = el("details");
        metadata.append(el("summary", t("Frontmatter 字段", "Frontmatter")),
            details(Object.entries(note.frontmatter)));
        body.append(metadata);
    }
    if (startEditing && note.editable) startEditor();

    function startEditor() {
        if (content.querySelector("textarea")) return;
        let current = note;
        const editor = textarea(note.body, 12);
        const preview = el("div");
        const banner = el("div", "", "banner error");
        banner.hidden = true;
        const split = el("div", "", "grid");
        split.append(field(t("Markdown 正文", "Markdown body"), editor), preview);
        content.replaceChildren(banner, split);
        const redraw = () => preview.replaceChildren(previewMarkdown(editor.value));
        editor.addEventListener("input", redraw);
        redraw();
        dirtyEditor = () => editor.value !== current.body;
        let conflict = false;
        let busy = false;
        const saveDirect = button(t("直接保存修改", "Save direct edit"), () => save("direct"), "primary");
        const propose = button(t("发起替代提案", "Create supersede proposal"), () => save("supersede"));
        const compare = button(t("比对磁盘版本", "Compare disk version"), async () => {
            const latest = await fetchNote(item);
            if (!latest.editable) throw new Error(t("磁盘版本已不可编辑。", "Disk version is no longer editable."));
            if (!await ask(t("比对磁盘版本", "Compare disk version"), {
                description: t("你的编辑会保留。请合并差异后再保存。", "Your edit will stay in the editor. Merge the differences before saving."),
                content: diffView(ui, latest.body, editor.value),
                action: t("更新基线并保留编辑", "Update baseline and preserve edits"),
            })) return;
            current = latest;
            conflict = false;
            banner.hidden = true;
            buttons();
        });
        const cancel = button(t("退出编辑", "Close editor"), async () => {
            if (busy || !await canCloseInspector()) return;
            dirtyEditor = null;
            showBody();
        });
        addActions(content, saveDirect, ...(note.studio ? [propose] : []), compare, cancel);
        buttons();
        editor.focus();

        function buttons() {
            saveDirect.disabled = propose.disabled = busy || conflict;
            compare.hidden = !conflict;
            editor.readOnly = busy;
        }

        async function save(mode) {
            if (busy || conflict) return;
            const pending = editor.value;
            if (mode === "direct" && !await ask(t("确认直接修改正式记忆", "Confirm direct canonical edit"), {
                items: [current.title, current.path],
                description: t("保存正文并刷新本地索引。", "Save the body and refresh the local index."),
                action: t("保存正式记忆", "Save canonical memory"),
            })) return;
            busy = true;
            buttons();
            try {
                const result = await api("/api/note/save", {
                    mode, id: current.path, expected_sha256: current.sha256, body: pending,
                });
                dirtyEditor = null;
                if (mode === "supersede") {
                    state.queues.proposals = {selected: result.path};
                    openPage("review", {queue: "proposals"});
                }
                await refresh(mode === "direct" ? t("笔记已保存。", "Note saved.") : t("已创建替代提案。", "Supersede proposal created."));
                await inspect(mode === "direct" ? item : result, inspectorItem?.trigger);
            } catch (error) {
                conflict = error.status === 409;
                banner.hidden = false;
                banner.textContent = conflict ? t("磁盘文件已变化，编辑仍保留。", "The file changed on disk. Your edits are preserved.") : error.message;
            } finally {
                busy = false;
                buttons();
            }
        }
    }
}

async function studio(item, entry) {
    if (!await canCloseInspector()) return;
    await openStudio($("studio-dialog"), noteKey(item), ui, {
        entry, types: state.data.server.proposal_types, sensitivities: state.data.server.sensitivities,
        onSaved: async (path, message) => {
            if (path?.startsWith("inbox/proposals/")) state.queues.proposals.selected = path;
            await refresh(message);
        },
    });
}

function dreaming(main, {dreaming: review}) {
    if (!review) {
        empty(main, "请刷新以读取 Dreaming 待审草案。");
        return;
    }
    if (review.unavailable) {
        main.append(el("p", `有 ${review.unavailable} 份计划无法读取或校验。`, "banner error"));
    }
    if (!review.count) {
        empty(main, "当前没有待审的 Dreaming 候选。");
        return;
    }
    const operations = {create: "新增", supersede: "替代", merge: "合并", retract: "撤回"};
    main.append(el("p", `${review.runs.length} 份待审计划 · ${review.count} 条候选`, "muted"));
    for (const run of review.runs) {
        const panel = section(run.project, main, "dream-review");
        panel.append(el("p", run.run_id, "metadata"));
        const list = el("div", "", "stack");
        for (const change of run.changes) {
            const item = el("details", "", "card");
            const body = el("div", "", "stack");
            body.append(
                el("p", operations[change.operation], "metadata"),
                el("p", change.claim),
                el("p", "提炼依据：" + change.reason),
                el("p", "适用范围：" + change.applicability),
            );
            if (change.target_ids.length) body.append(el("p", "关联记忆：" + change.target_ids.join("、")));
            const refs = el("ul");
            for (const ref of change.evidence_refs) {
                const row = el("li");
                row.append(el("code", ref));
                refs.append(row);
            }
            body.append(el("p", "证据引用", "metadata"), refs);
            item.append(el("summary", `${change.number}. ${change.title}`), body);
            list.append(item);
        }
        panel.append(list);
    }
}

const pages = {
    dreaming,
    overview, review, health, debugger: renderDebugger, conflicts, exposure, active, timeline, workboard,
    graph: (main, data) => { disposeGraph = mountGraph(main, data, ui, state.graph, inspect); },
};

function preference(key, fallback) {
    try { return localStorage.getItem("amh-" + key) ?? fallback; }
    catch { return fallback; }
}

function remember(key, value) {
    try { localStorage.setItem("amh-" + key, value); }
    catch { /* Browser storage is optional. */ }
}

function searchNotes() {
    if (!state.data) return;
    const search = input("search");
    search.placeholder = "输入问题、关键词或记忆标识符";
    const results = el("div", "", "stack dialog-list");
    results.setAttribute("aria-live", "polite");
    const content = el("div", "", "stack");
    content.append(field("搜索记忆", search), results);
    const items = [...state.data.graph.nodes, ...state.data.active_memories.filter(item => item.layer === "team")];
    let generation = 0, debounce;

    async function draw() {
        const request = ++generation;
        const query = search.value.trim();
        results.replaceChildren();
        if (!query) return;
        const direct = filterRows(items, {search: query}).slice(0, 20);
        let found;
        try {
            found = await api("/api/search?" + new URLSearchParams({q: query}));
        } catch (error) {
            if (generation !== request || search.value.trim() !== query || !search.isConnected) return;
            results.append(el("p", error.message, "muted"));
        }
        if (generation !== request || search.value.trim() !== query || !search.isConnected) return;
        if (found) {
            results.append(el("p", found.retrieval?.mode === "hybrid" ? "本地语义 + BM25" : "BM25 关键词检索", "muted"));
        }
        const matches = new Map();
        for (const item of [...direct, ...(found?.items ?? [])]) {
            const key = (item.layer === "team" ? "team:" : "") + (item.path ?? item.key);
            if (!matches.has(key)) matches.set(key, item);
        }
        if (!matches.size && found) empty(results);
        for (const item of [...matches.values()].slice(0, 20)) {
            const row = el("p");
            row.append(button(item.title, async () => {
                $("confirm-dialog").close();
                if (item.layer === "entity") {
                    state.graph.layer = "semantic";
                    openPage("graph", {focus: item.key});
                } else await inspect(item, $("search-notes"));
            }, "note-link"), " ", el("span", labelFor("type", item.type), "metadata"));
            results.append(row);
        }
    }
    search.addEventListener("input", () => {
        clearTimeout(debounce);
        debounce = setTimeout(draw, 220);
    });
    ask("全局查找记忆", {content, action: "关闭"});
    search.focus();
}

function start() {
    state.locale = preference("locale", "zh") === "en" ? "en" : "zh";
    document.documentElement.lang = state.locale === "en" ? "en" : "zh-CN";
    document.documentElement.dataset.theme = preference("theme", "dark") === "light" ? "light" : "dark";
    const tab = location.hash === "#studio" ? "review" : location.hash.slice(1);
    if (TABS.some(([id]) => id === tab)) state.tab = tab;
    $("menu-toggle").addEventListener("click", () => {
        const opened = $("navigation").dataset.open !== "true";
        $("navigation").dataset.open = String(opened);
        $("menu-toggle").setAttribute("aria-expanded", String(opened));
    });
    $("theme").addEventListener("click", () => {
        const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
        document.documentElement.dataset.theme = next;
        $("theme").textContent = next === "dark" ? t("☀ 浅色", "☀ Light") : t("☾ 深色", "☾ Dark");
        remember("theme", next);
    });
    window.addEventListener("keydown", event => {
        if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
            event.preventDefault();
            searchNotes();
        }
    });
    $("locale").addEventListener("click", async () => {
        if (!await canCloseInspector()) return;
        dirtyEditor = null;
        state.locale = state.locale === "en" ? "zh" : "en";
        document.documentElement.lang = state.locale === "en" ? "en" : "zh-CN";
        remember("locale", state.locale);
        render();
        if (inspectorItem) await inspect(inspectorItem, inspectorItem.trigger);
    });
    $("conflict-shortcut").addEventListener("click", () => openPage("conflicts", {allConflicts: true}));
    $("refresh").addEventListener("click", () => refresh(t("本地快照已刷新。", "Local snapshot refreshed.")));
    $("search-notes").addEventListener("click", searchNotes);
    window.addEventListener("hashchange", () => openPage(location.hash.slice(1)));
    window.addEventListener("keydown", event => {
        if (event.key === "Escape" && !event.defaultPrevented && !$("inspector").hidden &&
            !$("confirm-dialog").open && !$("studio-dialog").open) closeInspector();
    });
    window.addEventListener("beforeunload", event => {
        if (dirtyEditor?.() || $("studio-dialog").open) {
            event.preventDefault();
            event.returnValue = "";
        }
    });
    nav();
    refresh();
}

if (typeof document !== "undefined") start();
