import {mountGraph} from "./graph.js";
import {diffView, openStudio} from "./studio.js";
import {renderMarkdown} from "./markdown.js";
import {compareMemory, comparisonRefs, decisionCard, groupedProposals, kindGuide, nextProposal,
    proposalEditor, queuePreview} from "./review.js";

export const TABS = [
    ["overview", "◈", "总览"], ["health", "◷", "健康与维护"],
    ["review", "▤", "提案与采集"], ["conflicts", "⇄", "冲突裁决"],
    ["dreaming", "◇", "Dreaming 待审"],
    ["graph", "◎", "知识图谱"], ["active", "▱", "正式记忆库"],
    ["timeline", "↝", "演化时间线"], ["debugger", "⌘", "召回调试台"],
    ["exposure", "◉", "智能体访问权限"], ["workboard", "⊞", "任务看板"],
];
const GROUPS = {
    overview: "态势与维护", review: "审批与治理",
    graph: "图谱与知识库", debugger: "调试与权限",
    workboard: "任务协作",
};
const FILTERED = {
    denied_count: "权限拦截",
    redacted_count: "引用脱敏",
    anchor_demoted_count: "锚点降权",
    feedback_demoted_count: "反馈降权",
    budget_omitted_count: "超出预算",
    budget_compacted_count: "压缩为引用",
    legacy_exposure_only_count: "仅记录历史曝光",
    suppressed_low_utility_count: "默认包低效抑制",
};
const RULE_REASONS = {
    rule_unavailable: "存在不可用的硬规则或项目规则（因敏感度被限制为仅引用、正文为空或已隔离）",
    rule_budget: "硬规则总字节数超出当前预算上限，拒绝截断下发",
    rule_count: "硬规则数量超出单包上限",
};
const ACCESS = {allow: "全文", reference: "引用", deny: "拒绝"};
const EVENTS = {
    created: "创建", approved: "批准", updated: "更新",
    superseded: "被替代", recalled: "撤回", feedback: "反馈",
};
const AGES = ["0–30", "31–90", "91–180", "181+", "unknown"];
const STALE = {
    decay: "衰减降权", protected: "排序保护", other: "其他超期",
};
const VERIFY = {verified: "已验证", inferred: "推断", unverified: "待验证"};
const STATUSES = {
    proposed: ["待审", "warn"], pending: ["待审", "warn"], active: ["已入库", "good"],
    approved: ["已入库", "good"], rejected: ["已拒绝", "risk"], superseded: ["已被替代"],
    expired: ["已标记过期", "warn"], recalled: ["已撤回"], captured: ["已采集"], queued: ["排队中"], processed: ["已处理"],
    failed: ["处理失败", "risk"], normal: ["运行正常", "good"],
    restricted: ["访问受限", "warn"], shutdown: ["紧急停用", "risk"],
};
const LABELS = {
    status: Object.fromEntries(Object.entries(STATUSES).map(([key, [name]]) => [key, name])),
    type: {
        preference: "偏好", project_rule: "项目规则", decision: "决策", pitfall: "避坑记录",
        profile: "个人资料", procedural: "操作流程", knowledge_node: "知识节点",
        source: "来源", episode: "事件片段", capture: "采集", agent: "智能体",
        runbook: "操作手册", rule: "规则", fact: "事实", unknown: "其他记忆", evidence: "证据", topic: "主题", hard_rule: "硬性规则",
    },
    sensitivity: {
        public: "公开", "project-public": "项目内公开", "local-private": "本机私有",
        confidential: "机密", secret: "绝密",
    },
    layer: {personal: "个人", team: "团队只读"},
    scope: {global: "全局", project: "项目"},
    authority_level: {
        hard_rule: "硬性规则", project_rule: "项目规则", accepted_decision: "已采纳决策",
        trusted_source: "可信来源", external_source: "外部来源", inferred: "推断",
    },
    verification: VERIFY,
    risk: {
        prompt_boundary: "提示词边界", possible_pii: "可能含个人信息", instruction_override: "试图覆盖已有指令",
        approval_command: "包含审批命令", permission_escalation: "尝试提升权限", possible_egress: "可能向外传输数据",
        existing_risk_flags: "原有风险标记格式异常", risk_flags: "含风险标记", requires_human_approval: "需要人工审批",
        scope: "未限定到单个项目", cross_project: "跨项目", rule: "高优先级规则", external_or_tainted: "外部或受污染来源",
        imperative_rule: "命令式规则", shell_command: "包含终端命令", path_override: "尝试覆盖路径",
        governing_rule: "涉及治理级规则",
        governing_conflict: "同一主题涉及已有治理级规则",
        external_source: "来自外部来源",
        wide_scope: "涉及仓库级或跨项目范围",
        invalid_topic: "冲突主题格式异常，需要人工检查",
        individual_type: "此类型需要逐条审批",
        scoped_memory: "偏好限定于特定范围",
        similar_memory: "已有相似记忆",
        topic_conflict: "检测到同主题记忆",
        sensitive_memory: "敏感度较高或有待核实",
        proposer_policy: "提案者策略未满足低风险批审条件",
        personal_preference: "个人偏好，满足低风险批审条件",
        invalid_change_plan: "变更计划格式异常",
        targeted_change: "涉及替换、合并或撤回现有记忆",
        existing_id: "已有同标识符的正式记忆",
    },
    reason: {
        ...RULE_REASONS, pointer_limit: "摘要引用数量已达上限", incomplete_preference: "偏好内容不完整",
        denied: "权限不足", redacted: "内容已脱敏", budget: "超出预算", budget_exceeded: "超出预算",
        suppressed_low_utility: "低效记忆已暂停注入", auto_demoted_from_pack: "已自动移出默认召回包",
        reference_only: "仅允许引用", anchor_missing: "缺少锚点", anchor_invalid: "锚点无效",
        feedback_demoted: "因反馈降权", staleness_demoted: "因超期降权", stale: "已超期",
        outside_validity_window: "不在有效期内", superseded_by_newer_evidence: "已被更新的证据替代",
        overridden_by_authority: "高优先级记忆已覆盖", overridden_by_team_rule: "团队规则已覆盖",
    },
    section: {
        "Hard Rules": "硬规则", "Agent Context": "智能体上下文", "Task Memory": "任务记忆", "External References": "外部引用",
        "Project Context": "项目上下文", "Relevant Decisions": "相关决策", "Known Pitfalls": "已知问题",
        "User Profile References": "个人资料引用", "User Preference References": "偏好引用",
    },
    verdict: {helpful: "有用", misleading: "误导", verified: "已验证"},
    operation: {create: "新建提案", supersede: "替代现有记忆", keep: "保留现有记忆",
        merge: "合并记忆", resolve: "冲突裁决"},
    backend: {auto: "自动选择", "rule-assist": "本机规则辅助", local: "本机模型",
        "codex-cli": "Codex CLI", "responses-api": "Responses API"},
    handoff: {published: "已交接", accepted: "已接收", expired: "已过期"},
};
const state = {
    tab: "overview", queue: "proposals", queues: {proposals: {}, captures: {}},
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
const localized = (mapping, key) => mapping && Object.hasOwn(mapping, key) ? mapping[key] : key;
export const labelFor = (field, value) => localized(LABELS[field], value);
const string = value => value == null || value === "" ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value);
const unique = (rows, key) => [...new Set(rows.map(item => item[key]).filter(Boolean))].sort();
const fmt = value => Number(value ?? 0).toLocaleString("zh-CN");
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
        catch (error) { notify(error, true); }
    });
    return node;
}

function field(label, control, className = "") {
    const node = el("label", "", "field" + (className ? " " + className : ""));
    control.name ||= label;
    if (["project", "cwd", "task_id"].includes(control.name)) {
        control.setAttribute("autocorrect", "off");
        control.setAttribute("autocapitalize", "none");
        control.setAttribute("spellcheck", "false");
    }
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

function empty(parent, text = "暂无条目。") {
    parent.append(el("p", text, "empty"));
}

function section(title, container, className = "") {
    const node = el("section", "", "section " + className);
    if (title) node.append(el("h2", title));
    if (container) container.append(node);
    return node;
}

function statusBadge(status) {
    const [name, tone] = Object.hasOwn(STATUSES, status) ? STATUSES[status] : [status];
    return badge(name, tone);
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
    wrap.tabIndex = 0;
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", headers.join("、"));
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
    for (const field of ["type", "project", "sensitivity", "status", "tier"]) {
        const value = item[field];
        if (!value) continue;
        if (field === "status") row.append(statusBadge(value));
        else if (field === "tier") row.append(badge(value, value === "L3" ? "risk" : value === "L2" ? "warn" : "good"));
        else row.append(el("span", labelFor(field, value), "metadata"));
    }
    return row;
}

export function previewMarkdown(markdown) {
    return renderMarkdown(markdown, el);
}

export function apiErrorMessage(status, detail = "") {
    if (detail.startsWith("REVISION_CONFLICT:")) return "磁盘上的版本已变化，请核对最新版本后重试。";
    const messages = {
        "launch the console from its local CLI session": "请使用终端提供的一次性链接打开治理中心。",
        "invalid or expired launch link": "启动链接已失效，请重新运行 agent-memory-cli ui。",
        "note not found": "找不到这条记忆，可能已移动或移除。",
        "ambiguous note identifier; use its exact path": "有多个条目使用此标识符，请使用完整路径。",
        "proposal is no longer pending": "该提案已离开待审队列，请刷新后核对。",
        "batch contains a proposal that is no longer L1": "批次中有提案已不属于 L1，请刷新队列后重新选择。",
        "draft saved; its risk tier or approval destination changed. Review and confirm again":
            "草稿已保存。风险等级或入库位置已变化，请核对后重新确认。",
        "conflict peers changed since review": "待裁决的条目已变化，请刷新后重新核对。",
        "workboard entry changed since it was opened": "便笺已更新，请刷新后重试。",
        "draft title and body are required": "请填写草稿标题和正文。",
        "edited proposal requires confirmation of the current preview": "变更后的风险、目标或内容已变化，请重新预览确认。",
        "sensitive-looking content refused; sanitize the source locally first": "检测到疑似密钥或敏感内容，请移除后再保存。",
        "co-authoring refused likely secret content": "检测到疑似密钥，请移除后再保存。",
        "summary uses a reserved template heading": "摘要中请使用三级或更低层级的标题，避免与模板标题重复。",
        "invalid project": "请填写有效的项目标签，最多 128 个字符，不能包含路径分隔符。",
        "invalid cwd": "请填写绝对路径，最多 1024 个字符，不能包含上级目录跳转或控制字符。",
        "invalid task_id": "请核对任务标识符，只能使用英文字母、数字、点、下划线或连字符。",
        "unknown or conflicting project": "项目未登记或与目录绑定不符。请核对项目和工作目录。",
        "project scope requires a valid project": "请为项目范围填写有效的项目。",
        "team vault is detached": "团队记忆库当前未连接。",
        "invalid Origin or request token": "当前会话校验失败，请刷新后重试。",
    };
    if (Object.hasOwn(messages, detail)) return messages[detail];
    if (status === 400) return "请求内容未通过校验。";
    if (status === 403) return "当前操作受访问策略限制。";
    if (status === 404) return "找不到所请求的条目。";
    if (status === 409) return "当前状态已变化或操作存在冲突，请核对后重试。";
    return "本机服务暂时无法完成请求，请稍后重试。";
}

function renderError(parent, error, prefix = "") {
    parent.replaceChildren(el("p", prefix + error.message));
    if (error.detail) {
        const info = el("details");
        info.append(el("summary", "技术详情"), el("pre", error.detail));
        parent.append(info);
    }
}

async function api(path, payload) {
    const headers = payload === undefined ? {} : {"Content-Type": "application/json", "X-AMH-Token": state.token ?? ""};
    let response, data;
    try {
        response = await fetch(path, {
            method: payload === undefined ? "GET" : "POST", headers,
            body: payload === undefined ? undefined : JSON.stringify(payload),
            credentials: "same-origin", cache: "no-store",
        });
        data = await response.json();
    } catch (error) {
        if (error.name === "AbortError") throw error;
        throw new Error("无法读取本机服务，请确认 agent-memory-cli ui 仍在运行。");
    }
    if (!response.ok) {
        const detail = data.error ?? data.message ?? "";
        const error = new Error(apiErrorMessage(response.status, detail));
        error.detail = detail;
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
    panel.className = message ? "banner" + (error ? " error" : "") : "";
    if (message instanceof Error) renderError(panel, message);
    else panel.textContent = message ?? "";
}

function ask(title, {description, items, content, fields = [], action = "确认", danger = false} = {}) {
    const dialog = $("confirm-dialog");
    if (dialog.open) return Promise.resolve(null);
    dialog.replaceChildren();
    dialog.returnValue = "";
    const heading = el("h2", title);
    heading.id = "confirm-title";
    dialog.setAttribute("aria-labelledby", heading.id);
    const form = el("form", "", "stack");
    form.append(heading);
    dialog.removeAttribute("aria-describedby");
    if (description) {
        const summary = el("p", description);
        summary.id = "confirm-description";
        dialog.setAttribute("aria-describedby", summary.id);
        form.append(summary);
    }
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
    const cancel = button(action ? "取消" : "关闭", () => dialog.close("cancel"));
    const actions = addActions(form, cancel);
    if (action) {
        const submit = el("button", action, danger ? "danger" : "primary");
        submit.type = "submit";
        actions.append(submit);
    }
    dialog.append(form);
    return new Promise(resolve => {
        let result = null;
        form.addEventListener("submit", event => {
            event.preventDefault();
            if (!action) return;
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

const ui = {el, input, select, textarea, field, badge, button, empty, ask, api, labelFor, renderError,
    markdown: previewMarkdown, fetchNote};

function openPage(tab, options = {}) {
    if (tab === "studio") tab = "review";
    if (!TABS.some(([id]) => id === tab)) return;
    state.tab = tab;
    if (options.queue) state.queue = options.queue;
    if (options.allConflicts) state.filters.conflicts = "all";
    if (tab === "active" && options.filters) state.filters.active = {cards: state.filters.active?.cards, ...options.filters};
    else if (options.filters) Object.assign(state.queues[state.queue], options.filters);
    if (tab === "review") state.queues[state.queue].showDetail = Boolean(options.showDetail);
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
            panel.replaceChildren(el(state.data ? "strong" : "h1", "请先打开本机控制台会话"),
                el("p", "在终端进入安装目录并运行以下命令，然后即可刷新所选页面。", "muted"),
                el("pre", command));
            return;
        }
        notify(error, true);
        if (!state.data) $("view").replaceChildren(el("h1", "无法读取记忆库"),
            el("p", "连接恢复后，可点击顶栏的「刷新」重新读取。", "muted"));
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
    for (const [id, icon, label] of TABS) {
        if (GROUPS[id]) navigation.append(el("div", GROUPS[id], "nav-group"));
        const node = button("", () => openPage(id), "nav-button");
        const symbol = el("span", icon, "nav-icon");
        symbol.setAttribute("aria-hidden", "true");
        node.append(symbol, el("span", label));
        node.dataset.tab = id;
        if (id === state.tab) node.setAttribute("aria-current", "page");
        const count = id === "review" ? state.data?.counts.proposals + state.data?.counts.captures :
            id === "dreaming" ? state.data?.dreaming?.count :
            id === "conflicts" ? state.data?.conflicts.length : 0;
        if (count) node.append(el("span", count, "nav-count"));
        navigation.append(node);
    }
    $("search-notes").disabled = !state.data;
    $("theme").textContent = document.documentElement.dataset.theme === "dark" ? "切换浅色" : "切换深色";
    const status = $("emergency-state");
    status.replaceChildren();
    if (state.data) status.append(statusBadge(state.data.emergency.mode));
}

function render() {
    disposeGraph?.();
    disposeGraph = null;
    nav();
    if (!state.data) return;
    const main = $("view");
    const [, , label] = TABS.find(([id]) => id === state.tab);
    const heading = el("div", "", "page-heading");
    heading.append(el("h1", label));
    main.replaceChildren(heading);
    if (state.data.section_errors?.[state.tab] && state.tab !== "workboard") {
        main.append(el("p", "此页面暂时无法读取。请点击「刷新」重试。", "banner error"));
        return;
    }
    try {
        pages[state.tab](main, state.data, heading);
    } catch (error) {
        main.replaceChildren(heading, el("p", "此页面暂时无法显示。请点击「刷新」重试。", "banner error"));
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
        fill.style.width = ratio.toFixed(1) + "%";
        track.setAttribute("role", "meter");
        track.setAttribute("aria-label", key);
        track.setAttribute("aria-valuemin", "0");
        track.setAttribute("aria-valuenow", String(count));
        track.setAttribute("aria-valuemax", String(maximum));
        track.append(fill);
        row.append(clicked ? button(key, () => clicked(key), "note-link") : el("span", key), track, el("span", fmt(count), "chart-val"));
        parent.append(row);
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
    heading.append(button("打开知识图谱", () => openPage("graph"), "primary"));
    if (emergency.mode !== "normal" || emergency.reason) {
        const banner = el("div", "", "banner error");
        banner.append(el("strong", "紧急制动 · " + labelFor("status", emergency.mode)));
        if (emergency.reason) banner.append(el("p", emergency.reason));
        main.append(banner);
    }
    const gauges = el("div", "", "metrics four");
    gauges.append(
        gauge("L3 待审", fmt(actions.pending_by_tier.L3),
            "全部提案 " + counts.proposals, "risk",
            () => openPage("review", {queue: "proposals", filters: {tier: "L3", search: "", project: "", type: ""}})),
        gauge("待裁决记忆", fmt(actions.conflicts_count), "待人工裁决",
            "warn", () => openPage("conflicts")),
        gauge("超期 / 标记", counts.stale + " / " + counts.flagged, "健康巡检",
            "warn", () => openPage("health")),
        gauge("正式记忆健康", counts.active ? pct((counts.active - counts.flagged) / counts.active) : "—",
            "正式记忆 " + counts.active, "good", () => openPage("active")),
    );
    main.append(gauges);
    const queues = section("待处理队列", main);
    const queueCards = el("div", "", "grid three work-queues");
    for (const [title, items, tab, queue] of [
        ["近期提案", data.proposals.slice().sort((a, b) => b.tier.localeCompare(a.tier)), "review", "proposals"],
        ["采集条目", data.captures, "review", "captures"],
        ["待裁决组", data.conflicts, "conflicts", null],
    ]) {
        const card = el("article", "", "card");
        card.append(el("h3", title + " · " + items.length));
        for (const item of items.slice(0, 3)) {
            const row = el("p");
            row.append(button(item.title ?? conflictTitle(item), () => {
                if (queue) state.queues[queue] = {selected: item.path};
                openPage(tab, {queue, showDetail: Boolean(queue), allConflicts: !queue});
                if (!queue) document.getElementById("conflict-" + item.id)?.scrollIntoView();
            }, "note-link"));
            if (item.tier) row.append(" ", badge(item.tier, item.tier === "L3" ? "risk" : ""));
            card.append(row);
        }
        if (!items.length) empty(card);
        card.append(button("查看队列", () => openPage(tab, {queue})));
        queueCards.append(card);
    }
    queues.append(queueCards);
    const charts = el("div", "", "grid three");
    chart(section("记忆分层", charts), {
        ["正式"]: counts.active, ["待审"]: counts.proposals,
        ["采集"]: counts.captures, ["来源"]: telemetry.source_notes,
    });
    chart(section("各智能体的召回次数", charts), telemetry.packs_by_agent);
    chart(section("验证反馈", charts), {
        ["有用"]: diagnostics.feedback_counts?.helpful ?? 0,
        ["误导"]: diagnostics.feedback_counts?.misleading ?? 0,
        ["实测验证"]: diagnostics.feedback_counts?.verified ?? 0,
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
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", "待审队列");
    for (const [key, name] of [["proposals", "待审提案"], ["captures", "采集收件箱"]]) {
        const tab = button(name + " · " + fmt(data[key].length), () => openPage("review", {queue: key}),
            key === state.queue ? "selected" : "");
        tab.setAttribute("aria-pressed", String(key === state.queue));
        seg.append(tab);
    }
    tabs.append(seg);
    const batch = button("批量批准所选 L1", async () => {
        const confirmed = approvalEntries(selection, data.proposals);
        if (!confirmed.length) throw new Error("请选择仍有效的 L1 提案。");
        if (!await ask("确认批量批准", {
            description: "系统只批准下列精确版本。相似性重判可能跳过个别提案。",
            items: confirmed.map(item => item.title + " · " + item.id),
            action: "批准清单", danger: true,
        })) return;
        const result = await api("/api/proposals/action", {action: "batch-approve", entries: confirmed, confirmed: true});
        selection.clear();
        await refresh("已批准 " + result.count + (result.skipped.length
            ? "\n" + result.skipped.map(item => item.id + " · " + localized({
                "tier changed after a preceding approval": "前序提案入库后，风险等级已变化",
                "batch stopped": "批次已停止",
            }, item.reason)).join("\n") : ""));
    }, "primary");
    if (isProposal) tabs.append(batch);
    main.append(tabs);
    const toolbar = el("div", "", "toolbar");
    const split = el("div", "", "split review-split");
    const list = section("", split, "review-list");
    list.setAttribute("aria-label", "待审条目");
    const queue = el("div", "", "queue");
    const detail = section("", split, "review-detail stack");
    detail.setAttribute("aria-label", "审阅详情");
    list.append(toolbar, queue);
    main.append(split);
    const rows = isProposal ? items.map(item => ({...item, type: item.type || "unknown"})) :
        items.map(item => ({...item, tier: item.tier ?? "L3"}));
    const compact = matchMedia("(max-width: 900px)");
    const collapsed = settings.collapsed ??= new Set();
    let pageScroll = settings.pageScroll ?? 0;
    let detailRequest = 0;
    let visible = [];
    queue.addEventListener("scroll", () => {
        if (queue.clientHeight) settings.scroll = queue.scrollTop;
    });
    const clearFilters = filters(toolbar, settings, [
        ["search", "搜索队列"], ["tier", "风险等级", ["L1", "L2", "L3"]],
        ["project", "项目", unique(rows, "project")],
        ...(isProposal ? [["type", "类型", unique(rows, "type").map(kind => [kind, labelFor("type", kind)])]] : []),
    ], showQueue);
    showQueue();

    function showQueue() {
        const filtered = filterRows(rows, {search: settings.search, tier: settings.tier,
            project: settings.project, type: isProposal ? settings.type : undefined});
        const groups = isProposal ? groupedProposals(filtered) : new Map([["", filtered]]);
        visible = [...groups.values()].flat();
        if (!visible.some(item => item.path === settings.selected)) settings.selected = visible[0]?.path;
        split.dataset.detail = settings.showDetail && Boolean(settings.selected) ? "true" : "false";
        queue.replaceChildren();
        for (const [kind, group] of groups) {
            if (!kind) {
                queue.append(...group.map(queueRow));
                continue;
            }
            const partition = el("details", "", "review-group");
            partition.open = !collapsed.has(kind);
            const title = el("summary");
            title.append(el("strong", labelFor("type", kind)), badge(fmt(group.length)),
                el("span", kindGuide(kind)[0], "metadata"));
            partition.append(title, ...group.map(queueRow));
            partition.addEventListener("toggle", () => {
                if (partition.open) collapsed.delete(kind);
                else collapsed.add(kind);
            });
            queue.append(partition);
        }
        if (!visible.length) empty(queue, "没有匹配的待审条目。");
        if (queue.clientHeight) queue.scrollTop = settings.scroll ?? 0;
        batch.disabled = !selection.size;
        showDetail(visible.find(item => item.path === settings.selected));
        if (settings.advance) {
            settings.advance = false;
            const heading = detail.querySelector("h2");
            if (heading) {
                heading.focus({preventScroll: true});
                split.scrollIntoView({block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches
                    ? "instant" : "smooth"});
            } else toolbar.querySelector("input")?.focus({preventScroll: true});
        }
    }

    function openPending(path) {
        const target = rows.find(row => row.path === path);
        if (!target) return;
        if (!visible.some(row => row.path === path)) {
            clearFilters();
        }
        settings.selected = path;
        settings.showDetail = true;
        collapsed.delete(target.type);
        settings.advance = true;
        showQueue();
    }

    function queueRow(item) {
        const line = el("div", "", "review-queue-line");
        const row = button("", () => {
            settings.selected = item.path;
            if (compact.matches) {
                settings.showDetail = true;
                settings.scroll = queue.scrollTop;
                settings.pageScroll = pageScroll = window.scrollY;
            }
            showQueue();
            if (compact.matches) {
                detail.querySelector("h2")?.focus({preventScroll: true});
                split.scrollIntoView({block: "start"});
            } else queue.querySelector(".selected")?.focus({preventScroll: true});
        }, "queue-item" + (item.path === settings.selected ? " selected" : ""));
        row.append(el("strong", item.title));
        if (isProposal) row.append(el("small", queuePreview(item), "queue-preview"));
        row.append(el("small", [item.tier, item.project, labelFor("sensitivity", item.sensitivity)]
            .filter(Boolean).join(" · "), "muted"));
        if (item.path === settings.selected) row.setAttribute("aria-current", "true");
        if (isProposal && item.tier === "L1") {
            const choose = input("checkbox");
            choose.checked = selection.has(item.proposal_key);
            choose.setAttribute("aria-label", "纳入批处理 · " + item.title);
            choose.addEventListener("change", () => {
                if (choose.checked) selection.add(item.proposal_key);
                else selection.delete(item.proposal_key);
                batch.disabled = !selection.size;
            });
            line.append(choose);
        }
        line.append(row);
        return line;
    }

    async function advance(item, message) {
        const next = nextProposal(visible, item.path);
        settings.selected = next;
        settings.advance = true;
        if (next) collapsed.delete(visible.find(row => row.path === next)?.type);
        await refresh(message);
    }

    async function showDetail(item) {
        const request = ++detailRequest;
        detail.replaceChildren();
        if (!item) return empty(detail);
        const heading = el("h2", item.title);
        heading.tabIndex = -1;
        const back = button("返回队列", () => {
            settings.showDetail = false;
            split.dataset.detail = "false";
            queue.scrollTop = settings.scroll ?? 0;
            window.scrollTo(0, pageScroll);
            const active = queue.querySelector(".selected");
            (active?.closest("details:not([open])")?.querySelector("summary") ?? active)?.focus({preventScroll: true});
        }, "queue-return");
        const actions = el("div", "", isProposal ? "actions review-actions" : "actions");
        const content = el("div", "正在读取原文…", "review-body");
        content.setAttribute("aria-busy", "true");
        detail.append(back, heading, actions, content);
        try {
            const note = await fetchNote(item);
            if (request !== detailRequest || !detail.isConnected) return;
            const inspector = button("打开检查器", event => inspect(item, event.currentTarget));
            const ai = button("AI 协同修订", () => studio(item, isProposal ? undefined : "promote-capture"));
            if (!isProposal) {
                const evidence = el("div", "", "stack");
                evidence.append(decorate(item));
                if (item.tier === "L3") {
                    evidence.append(el("div", "高风险 · 请先检查根证据与写入目标。", "banner warn"));
                }
                if (item.similar?.length) {
                    const related = el("div", "", "banner warn stack");
                    related.append(el("strong", "相似记忆"), ...item.similar.map(memory => link(memory)));
                    evidence.append(related);
                }
                evidence.append(el("h3", "根证据"));
                for (const source of item.evidence ?? []) {
                    evidence.append(source.path ? link(source) : el("p", source.title + " · 未解析为本地笔记"));
                }
                if (!item.evidence?.length) empty(evidence, "没有已解析证据。");
                content.replaceChildren(evidence, previewMarkdown(note.body));
                actions.append(inspector, ...(note.studio ? [ai] : []));
                return;
            }
            const comparison = el("div", "", "review-comparisons stack");
            const card = decisionCard(ui, item, note, {link});
            const modify = button("微调 / 编辑", () => {
                const knownProjects = [...new Set([
                    ...(data.proposals ?? []).map(row => row.project),
                    ...(data.graph?.nodes ?? []).map(node => node.project),
                ].filter(Boolean).map(name => name.includes("/") ? name.replace(/\/+$/u, "").split("/").pop() : name))].sort();
                const editor = proposalEditor(ui, item, note, data.server.proposal_types, actions, {
                    saved: () => refresh("修改已保存，提案仍在待审队列。"),
                    reload: () => refresh(),
                    approved: () => advance(item, "已保存微调并批准入库。"),
                    cancel: () => {
                        showCard();
                        modify.focus();
                    },
                }, {projects: knownProjects});
                content.replaceChildren(editor.panel);
                editor.focus();
            });
            const approve = button("批准", () => reviewAction(item, note, "approve", advance),
                item.tier === "L3" ? "danger" : "primary");
            const reject = button("拒绝", () => reviewAction(item, note, "reject", advance), "danger");
            function showCard() {
                content.replaceChildren(card, comparison);
                actions.replaceChildren();
                if (item.revision === note.sha256 && note.status === "proposed") {
                    actions.append(approve, reject);
                    if (note.review?.editable) actions.append(modify);
                } else actions.append(button("版本已变化，刷新队列", () => refresh()));
                actions.append(inspector, ...(note.studio ? [ai] : []));
            }
            showCard();
            const peers = comparisonRefs(item, note, data);
            if (peers.length) {
                comparison.append(el("h3", "现有记忆与候选对比"));
                const results = await Promise.allSettled(peers.map(peer => peer.path ? fetchNote(peer) :
                    Promise.reject(new Error("unresolved"))));
                if (request !== detailRequest || !detail.isConnected) return;
                results.forEach((result, index) => {
                    const peer = peers[index];
                    if (result.status === "fulfilled") {
                        const jump = peer.reason === "相似待审候选" ? () => openPending(peer.path) : undefined;
                        comparison.append(compareMemory(ui, peer, note, result.value, jump));
                    }
                    else comparison.append(el("p", peer.title + " · 无法读取对比版本", "muted"));
                });
                if (results.length === 1 && comparison.lastElementChild?.tagName === "DETAILS") {
                    comparison.lastElementChild.open = true;
                }
            } else if (!data.section_errors?.conflicts) {
                comparison.append(el("p", "未检索到同主题的正式记忆或待审候选。", "muted"));
            }
        } catch (error) {
            if (error.name !== "AbortError" && request === detailRequest && detail.isConnected) renderError(content, error);
        } finally {
            content.setAttribute("aria-busy", "false");
        }
    }
}

async function reviewAction(item, note, action, advance) {
    const approves = action === "approve";
    const reason = required(textarea("", 3));
    reason.maxLength = 2000;
    const response = await ask(approves ? "确认批准此版本" : "确认拒绝此提案", {
        description: approves ? "批准会将这一精确版本归档到正式记忆。" : "",
        items: [confirmationText(item), item.approval_target].filter(Boolean),
        fields: approves ? [] : [["reason", "拒绝理由", reason]],
        action: approves ? "批准并归档" : "拒绝提案", danger: true,
    });
    if (!response) return;
    await api("/api/proposals/action", {action, id: item.proposal_key, revision: note.sha256, ...response});
    await advance(item, approves ? "已批准并归档。" : "提案已拒绝。");
}

function filters(toolbar, settings, definitions, changed) {
    const controls = new Map();
    for (const [key, label, values] of definitions) {
        const node = values ? select(values, settings[key], "全部") : input("search", settings[key] ?? "");
        if (!values) node.placeholder = "输入标题、标识符或路径";
        node.addEventListener(values ? "change" : "input", () => {
            settings[key] = node.value;
            changed();
        });
        controls.set(key, node);
        toolbar.append(field(label, node, values ? "" : "search"));
    }
    function clear() {
        for (const [key, node] of controls) settings[key] = node.value = "";
    }
    toolbar.append(button("清除筛选", () => {
        clear();
        changed();
    }));
    return clear;
}

function ageGroup(days) {
    if (days == null) return "unknown";
    if (days <= 30) return AGES[0];
    if (days <= 90) return AGES[1];
    if (days <= 180) return AGES[2];
    return AGES[3];
}

function renderProjectRegistry(main, registry) {
    const panel = section("项目范围与目录绑定", main, "stack project-registry");
    if (!registry) return empty(panel, "暂时无法读取项目登记信息。");
    const {projects, ignored_roots: ignored, unregistered_projects: drift} = registry;
    panel.append(el("p", "已登记 " + fmt(projects.length) + " 个项目 · 新 Git 仓库自动注册：" +
        (registry.auto_register ? "已开启" : "未开启") + (ignored.length ? " · 已忽略目录 " + fmt(ignored.length) + " 个" : "")));
    const inspectProject = project => openPage("active", {filters: {project}});
    if (projects.length) {
        table(panel, ["项目", "绑定目录", "正式记忆", "待审提案", "确认方式", "操作"], projects.map(row => {
            const paths = el("div");
            for (const path of row.roots) paths.append(el("p", path));
            const method = localized({"auto:git-root": "Git 仓库自动注册", user: "用户确认"}, row.confirmed_by);
            return [button(row.id, () => inspectProject(row.id), "note-link"), paths,
                fmt(row.active_count), fmt(row.proposal_count), method, button("调试召回", () => {
                    state.debugger = {...state.debugger, project: row.id, cwd: "", task_id: "", result: null};
                    openPage("debugger");
                })];
        }));
    }
    if (ignored.length) panel.append(el("p", "已排除目录：" + ignored.join(" · "), "muted"));
    if (drift.length) {
        const warning = el("div", "", "banner warn");
        for (const row of drift) {
            const line = el("p", "发现未登记的历史项目标签：" + row.project + "（" + fmt(row.active_count) + " 条正式记忆） ");
            const inspect = button("查看正式记忆", () => inspectProject(row.project), "note-link");
            inspect.setAttribute("aria-label", "查看正式记忆：" + row.project);
            line.append(inspect);
            warning.append(line);
        }
        panel.append(warning);
    }
}

function renderPackSummary(main, summary, observed) {
    const panel = section("召回包运行监控", main, "stack");
    if (!summary) return empty(panel, "暂无召回包统计。");
    table(panel, ["已记录召回包", "硬规则阻断次数", "平均下发字节", "含压缩或脱敏引用的包数", "支持回执签收包数"], [[
        fmt(summary.total_packs), fmt(summary.rules_blocked_count),
        summary.avg_content_bytes == null ? "—" : fmt(summary.avg_content_bytes),
        fmt(summary.pointer_packs_count), fmt(summary.receipt_capable_count),
    ]]);
    panel.append(el("p", "仅统计非委托召回包。摘要二次展开读取：" +
        (observed == null ? "暂无数据" : observed ? "已有记录" : "尚未观察到"), "muted"));
}

function health(main, data, heading) {
    const diagnostics = data.diagnostics;
    heading.append(button("预览续期", renew, "primary"));
    const metrics = el("div", "", "metrics three");
    metrics.append(
        gauge("误导反馈率",
            diagnostics.feedback_counts?.helpful || diagnostics.feedback_counts?.misleading
            ? pct(diagnostics.misleading_recall_rate) : "—",
        "有用与误导反馈", "warn"),
        gauge("近 30 天生命周期改动率", pct(diagnostics.churn_rate_30d),
            fmt(diagnostics.churn_count_30d) + " 条替代、撤回或驳回", ""),
        gauge("默认包暂停注入", fmt(diagnostics.auto_suppressed_from_pack?.length),
            "按需搜索仍可用", "good"),
    );
    main.append(metrics);
    renderProjectRegistry(main, data.project_registry);
    renderPackSummary(main, data.telemetry?.pack_summary, diagnostics.followup_reads_observed);
    const active = data.active_memories.filter(item => item.layer === "personal");
    const charts = el("div", "", "grid");
    const agePanel = section("记忆年龄", charts);
    const verifyPanel = section("验证情况", charts);
    const facet = section("年龄与验证明细");
    const ageLabel = key => key === "unknown" ? "未知" : key + " 天";
    const ages = Object.fromEntries(AGES.map(key => [ageLabel(key), active.filter(item => ageGroup(item.age_days) === key).length]));
    const verification = Object.fromEntries(Object.keys(VERIFY).map(key => [
        localized(VERIFY, key), active.filter(item => item.verification === key).length,
    ]));
    const results = el("div");
    const filtersRow = el("div", "", "toolbar");
    const selectedAge = select(AGES.map(key => [key, ageLabel(key)]), "", "全部年龄");
    const selectedVerification = select(Object.keys(VERIFY).map(key => [key, localized(VERIFY, key)]), "", "全部验证状态");
    function drill() {
        results.replaceChildren();
        const matches = active.filter(item => (!selectedAge.value || ageGroup(item.age_days) === selectedAge.value)
            && (!selectedVerification.value || item.verification === selectedVerification.value));
        table(results, ["记忆", "年龄", "验证"],
            matches.map(item => [link(item), item.age_days ?? "—", localized(VERIFY, item.verification)]));
    }
    selectedAge.addEventListener("change", drill);
    selectedVerification.addEventListener("change", drill);
    chart(agePanel, ages, label => { selectedAge.value = AGES.find(key => ageLabel(key) === label); drill(); });
    chart(verifyPanel, verification, label => {
        selectedVerification.value = Object.keys(VERIFY).find(key => localized(VERIFY, key) === label);
        drill();
    });
    filtersRow.append(field("年龄", selectedAge), field("验证", selectedVerification));
    facet.append(filtersRow, results);
    drill();
    main.append(charts, facet);
    const stale = section("超期巡检", main);
    const groups = el("div", "", "grid three");
    for (const [key, names] of Object.entries(STALE)) {
        const panel = el("div", "", "card");
        const notes = active.filter(item => item.stale_warning && item.stale_group === key);
        panel.append(el("h3", names + " · " + fmt(notes.length)));
        for (const note of notes) {
            const row = el("p");
            row.append(link(note), " · " + note.stale_warning.days_since + " 天");
            panel.append(row);
        }
        if (!notes.length) empty(panel);
        groups.append(panel);
    }
    stale.append(groups);
    const suppressed = section("默认包注入管理", main, "stack");
    for (const item of diagnostics.auto_suppressed_from_pack ?? []) {
        const line = el("div", "", "card");
        line.append(link(item), el("p", item.explanation));
        addActions(line, button("恢复默认注入", () => toggleInjection(item, true)));
        suppressed.append(line);
    }
    for (const item of active.filter(item => item.pack_pin)) {
        const line = el("div", "", "card");
        line.append(link(item), " ", badge("注入已固定", "good"));
        addActions(line, button("恢复自动判定", () => toggleInjection(item, false)));
        suppressed.append(line);
    }
    if (suppressed.children.length === 1) empty(suppressed);
    const evidence = section("反馈证据与事件归因", main);
    addActions(evidence, button("预览事件归因", reviewEpisodes));
    table(evidence, ["条目", "信号", "证据", "时间"],
        (diagnostics.evidence_stories ?? []).map(item => [
            link(item), [labelFor("verdict", item.verdict), item.signal_source, item.agent].filter(Boolean).join(" · "),
            item.evidence, item.created_at,
        ]));
}

async function reviewEpisodes() {
    const endpoint = "/api/hygiene";
    const preview = await api(endpoint, {action: "episode-preview"});
    if (!preview.candidates.length) return notify("当前没有可归因的新反馈。");
    const list = preview.candidates.map(item => [item.memory_id, labelFor("verdict", item.verdict), item.evidence].join(" · "));
    if (!await ask("确认记录归因反馈", {
        items: list, action: "写入反馈",
    })) return;
    await api(endpoint, {action: "episode-apply", preview_revision: preview.preview_revision});
    await refresh("归因反馈已记录。");
}

async function renew() {
    const result = await api("/api/hygiene", {action: "renew-preview"});
    if (!result.eligible.length) return notify("当前没有符合条件的续期条目。");
    if (!await ask("确认续期", {
        description: "将核对本次预览的候选版本后更新验证日期。",
        items: result.eligible.map(item => item.id + " · " + item.path),
        action: "应用续期",
    })) return;
    const updated = await api("/api/hygiene", {action: "renew-apply", preview_revision: result.preview_revision});
    await refresh("已续期 " + updated.updated_paths.length);
}

async function toggleInjection(item, enabled) {
    if (!await ask(enabled ? "恢复默认注入" : "恢复自动判定", {
        items: [item.title ?? item.id],
    })) return;
    await api("/api/hygiene", {action: enabled ? "restore-injection" : "reset-injection", id: noteKey(item)});
    await refresh("默认包注入设置已更新。");
}

function renderDebugger(main, data) {
    const saved = state.debugger;
    const panel = section("", main, "stack");
    const form = el("form", "", "form");
    const toolbar = el("div", "", "grid four");
    const agent = select(data.agents.map(item => item.id), saved.agent ?? data.agents[0]?.id);
    const project = input("text", saved.project);
    project.placeholder = "留空则按工作目录匹配";
    const list = el("datalist");
    list.id = "debug-projects";
    project.setAttribute("list", list.id);
    const projects = new Set([...(data.project_registry?.projects ?? []).map(row => row.id),
        ...unique(data.active_memories, "project")]);
    for (const name of [...projects].sort()) {
        const option = el("option");
        option.value = name;
        list.append(option);
    }
    const cwd = input("text", saved.cwd);
    cwd.placeholder = "如 /work/example-project（可选）";
    const taskId = input("text", saved.task_id);
    taskId.placeholder = "可选，关联任务看板";
    const cap = select(data.server.sensitivities.filter(level => level !== "secret")
        .map(level => [level, labelFor("sensitivity", level)]), saved.delegation_sensitivity ?? "", "无委托对比");
    const budget = input("number", saved.budget ?? 6000);
    budget.min = 1;
    budget.max = 12000;
    const task = required(textarea(saved.task, 3));
    const submit = el("button", "模拟召回", "primary");
    const results = el("div", "", "grid pack-results");
    submit.type = "submit";
    for (const [key, control] of Object.entries({agent, project, cwd, task_id: taskId, budget, task, delegation_sensitivity: cap})) {
        control.name = key;
    }
    toolbar.append(field("智能体", agent), field("项目", project), field("词元预算", budget),
        field("委托敏感度上限", cap));
    const scope = el("div", "", "grid");
    scope.append(field("工作目录 (cwd)", cwd), field("任务标识符", taskId));
    form.append(toolbar, list, scope, field("任务", task), submit);
    panel.append(el("p", "只读模拟使用关键词检索，不会登记目录或写入召回记录。", "muted"), form);
    main.append(results);

    function showPack(title, pack) {
        const box = section(title, results, "stack");
        const reasons = pack.rules_incomplete_reasons ?? [];
        if (pack.action === "reload_required" || pack.rules_incomplete || reasons.length) {
            const alert = el("div", "", "banner error");
            alert.setAttribute("role", "alert");
            alert.append(el("strong", "硬规则完整性保护已阻断下发。请核对规则和预算后重新召回。"));
            for (const reason of reasons) alert.append(el("p", labelFor("reason", reason)));
            box.append(alert);
        }
        const bytes = pack.content_bytes ?? new TextEncoder().encode(pack.content ?? "").length;
        box.append(el("p", "命中项目：" + (pack.project || "全局（未命中特定项目）")),
            el("p", "UTF-8 字节 " + fmt(bytes) + " / 预算上限 " + fmt(pack.budget_tokens) + " 词元", "muted"));
        if (pack.recall_id) box.append(el("p", "召回标识符：" + pack.recall_id, "metadata"));
        const selected = el("div", "", "badges");
        for (const id of pack.source_ids ?? []) {
            const candidate = data.active_memories.find(item => item.id === id);
            selected.append(candidate ? link(candidate) : badge(id));
        }
        box.append(selected);
        const counters = Object.fromEntries(Object.entries(FILTERED).map(([key, value]) => [
            value, pack.filtered_summary?.[key] ?? 0,
        ]));
        chart(box, counters);
        const explanations = el("details");
        explanations.append(el("summary", "查看选择与过滤原因"));
        table(explanations, ["条目", "段落", "原因"],
            (pack.filtered_items ?? []).map(item => [item.id, labelFor("section", item.section), labelFor("reason", item.reason)]));
        for (const item of pack.explanations ?? []) {
            explanations.append(details([
                ["入选条目", item.id], ["路径", item.path], ["段落", labelFor("section", item.section)],
                ["分层", labelFor("layer", item.layer)], ["匹配词", item.matched_terms?.join("、")],
                ["BM25 得分", item.bm25_score], ["降权", item.demoted ? "是" : "否"],
                ["提示", item.warnings?.map(reason => labelFor("reason", reason)).join("、")],
                ...[["关键词排名", item.lexical_rank], ["语义排名", item.semantic_rank], ["余弦相似度", item.cosine_similarity]]
                    .filter(([, value]) => value != null),
            ]));
        }
        box.append(explanations);
        const content = el("details");
        content.append(el("summary", "完整召回包"), el("pre", pack.content, "markdown"));
        box.append(content);
    }

    function draw() {
        results.replaceChildren();
        if (!saved.result) return;
        showPack("完整权限下的召回包", saved.result.full);
        if (saved.result.delegated) showPack("受限委托包", saved.result.delegated);
    }
    form.addEventListener("submit", async event => {
        event.preventDefault();
        submit.disabled = true;
        const values = {agent: agent.value, project: project.value.trim(), budget: Number(budget.value), task: task.value,
            cwd: cwd.value.trim(), task_id: taskId.value.trim(), delegation_sensitivity: cap.value};
        saved.result = null;
        notify("");
        draw();
        try {
            saved.result = await api("/api/simulate-pack", values);
            Object.assign(saved, values);
            draw();
        } catch (error) {
            notify(error, true);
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
    const fields = [["reason", "裁决理由", reason]];
    if (!selected) fields.push(["merge_title", "合并后标题", required(input("text", group.topic_key))],
        ["merge_body", "合并后正文", required(textarea("", 6))]);
    const values = await ask("确认拟定冲突裁决", {
        description: "此操作生成待审提案。批准时才应用裁决。",
        items: group.items.map(item => item.id + " · " + item.title + (item === selected ? " · 保留" : "")),
        fields, action: "创建裁决提案", danger: true,
    });
    if (!values) return;
    const result = await api("/api/conflicts/resolve", {
        ...values, topic_key: group.topic_key, scope: group.scope, project: group.project,
        keep: selected?.id ?? null, revisions: Object.fromEntries(group.items.map(item => [item.id, item.revision])),
    });
    state.queues.proposals = {selected: result.path ?? "inbox/proposals/" + result.proposal_id + ".md"};
    openPage("review", {queue: "proposals"});
    await refresh("已生成裁决提案。");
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
    const box = section("策略明细" + " · " + settings.agent, main);
    const controls = el("div", "", "toolbar");
    const body = el("div");
    box.append(controls, body);
    function draw() {
        body.replaceChildren();
        const items = filterRows(current.items, {search: settings.search, access: settings.access, project: settings.project});
        table(body, ["记忆", "项目", "敏感度", "访问"],
            items.map(item => [link(item), item.project, labelFor("sensitivity", item.sensitivity), badge(localized(ACCESS, item.access),
                item.access === "allow" ? "good" : item.access === "deny" ? "risk" : "warn")]));
    }
    filters(controls, settings, [["search", "搜索"], ["access", "访问",
        Object.keys(ACCESS).map(key => [key, localized(ACCESS, key)])], ["project", "项目", unique(current.items, "project")]], draw);
    draw();
}

function active(main, data, heading) {
    const settings = state.filters.active ??= {};
    const items = data.active_memories.map(item => ({...item, starter: item.pack_id ?? "none"}));
    const toolbar = el("div", "", "toolbar");
    const results = el("div");
    const toggle = button(settings.cards ? "表格视图" : "卡片视图", () => {
        settings.cards = !settings.cards;
        render();
    });
    heading.append(toggle);
    main.append(toolbar, results);
    if (data.overlay.attached) main.append(el("p", "团队只读记忆 " +
        fmt(data.overlay.team_memory_count) + " · " + "防火墙拦截 " + fmt(data.overlay.team_firewall_blocked), "muted"));
    function actionButtons(item) {
        const actions = el("div", "", "badges");
        if (item.layer !== "personal") return badge("只读");
        actions.append(button("有用", () => feedback(item, "helpful")),
            button("误导", () => feedback(item, "misleading")));
        if (item.path.startsWith("wiki/")) actions.append(
            button("编辑", event => inspect(item, event.currentTarget, true)),
            button("撤回", () => recall(item), "danger"));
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
            table(results, ["记忆", "项目", "类型",
                "敏感度", "分层", "操作"],
            filtered.map(item => [link(item), item.project, labelFor("type", item.type),
                labelFor("sensitivity", item.sensitivity), labelFor("layer", item.layer), actionButtons(item)]));
        }
    }
    function settingsFields() {
        const {cards, ...chosen} = settings;
        return chosen;
    }
    const projects = unique(items, "project");
    if (settings.project && !projects.includes(settings.project)) projects.push(settings.project);
    filters(toolbar, settings, [
        ["search", "搜索"], ["project", "项目", projects],
        ["type", "类型", unique(items, "type").map(key => [key, labelFor("type", key)])],
        ["sensitivity", "敏感度", unique(items, "sensitivity").map(key => [key, labelFor("sensitivity", key)])],
        ["layer", "记忆分层", [["personal", "个人"], ["team", "团队只读"]]],
        ["starter", "启动包", unique(items, "starter").map(key => [key, key === "none" ? "无" : key])],
    ], draw);
    draw();
}

async function feedback(item, signal) {
    await api("/api/hygiene", {action: "feedback", id: noteKey(item), signal});
    await refresh("反馈已记录。");
}

async function recall(item) {
    const reason = required(textarea("", 3));
    reason.maxLength = 2000;
    const values = await ask("确认撤回正式记忆", {
        items: [item.title, item.path].filter(Boolean), fields: [["reason", "撤回理由", reason]],
        action: "撤回记忆", danger: true,
    });
    if (!values) return;
    await api("/api/hygiene", {action: "recall", id: noteKey(item), ...values});
    await refresh("记忆已撤回。");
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
            row.append(time, descriptor, button("定位图谱", () => openPage("graph", {focus: event.path})));
            stream.append(row);
        }
        if (!visible.length) empty(stream);
    }
    filters(toolbar, settings, [["project", "项目", unique(data.timeline, "project")], ["kind", "事件",
        Object.keys(EVENTS).map(key => [key, localized(EVENTS, key)])]], draw);
    draw();
}

function workboard(main, data, heading) {
    const agents = data.agents.map(item => item.id);
    const settings = state.filters.workboard ??= {};
    const agent = select(agents, settings.agent ?? "codex");
    const toolbar = el("div", "", "toolbar");
    toolbar.append(field("以此智能体身份查看", agent));
    const board = el("div", "", "grid");
    main.append(toolbar, board);
    heading.append(button("发布任务便笺", () => editTask(agent.value), "primary"));
    let request = 0;

    function draw(listing) {
        board.replaceChildren();
        if (!listing.tasks.length) empty(board, "没有有效期内的任务便笺。");
        for (const task of listing.tasks) {
            const card = section(task.task_id, board, "stack");
            card.append(badge(task.active_count + " 条有效便笺", "good"));
            if (task.denied_count) card.append(badge(task.denied_count + " 条无权查看", "warn"));
            for (const entry of task.entries) {
                const item = el("article", "", "card");
                item.append(el("p", [entry.author_agent, labelFor("sensitivity", entry.sensitivity), entry.project]
                    .filter(Boolean).join(" · "), "muted"),
                    previewMarkdown(entry.note ?? entry.summary));
                if (entry.expires_at) item.append(el("small", "过期时间" + " · " + entry.expires_at, "muted"));
                if (entry.author_agent === agent.value && entry.access === "allow") {
                    addActions(item, button("更新便笺", () => editTask(agent.value, entry)));
                }
                card.append(item);
            }
            if (task.handoff) {
                const record = task.handoff;
                const box = el("details");
                const expires = Date.parse(record.expires_at);
                box.append(el("summary", "交接记录" + " · " + (expires < Date.now()
                    ? "已过期" : labelFor("handoff", record.status) ?? "有效")), details([
                    ["接收方", record.recipient], ["到期", record.expires_at],
                    ["证据哈希", record.evidence_hashes],
                ]));
                card.append(box);
            }
        }
        if (listing.expired_count) board.append(el("p",
            "已过期便笺 " + listing.expired_count, "muted"));
    }

    async function change() {
        settings.agent = agent.value;
        const current = ++request;
        try {
            const result = await api("/api/workboard", {action: "list", agent: agent.value});
            if (request === current && board.isConnected) draw(result);
        } catch (error) {
            if (error.name !== "AbortError" && request === current && board.isConnected) renderError(board, error);
        }
    }
    agent.addEventListener("change", change);
    if (agent.value === "codex" && data.workboard) draw(data.workboard);
    else change();
}

async function editTask(agent, entry) {
    const note = required(textarea(entry?.note, 5));
    const fields = [["note", "便笺内容", note]];
    if (!entry) {
        const ttl = input("number", 24);
        ttl.min = 1;
        ttl.max = 72;
        fields.unshift(["task_id", "任务标识符", required(input("text"))], ["project", "项目", input("text")]);
        fields.push(["blockers", "阻塞", textarea("", 2)], ["next", "下一步", textarea("", 2)],
            ["ttl", "有效期（小时）", ttl]);
    }
    const values = await ask(entry ? "更新任务便笺" : "发布任务便笺", {
        description: agent, fields, action: "保存便笺",
    });
    if (!values) return;
    if (entry) {
        await api("/api/workboard", {action: "update", agent, task_id: entry.task_id, entry_id: entry.entry_id,
            expected_updated_at: entry.updated_at ?? entry.created_at, note: values.note});
    } else {
        const text = [values.note, values.blockers && "## " + "阻塞" + "\n" + values.blockers,
            values.next && "## " + "下一步" + "\n" + values.next].filter(Boolean).join("\n\n");
        await api("/api/workboard", {action: "post", agent, task_id: values.task_id, project: values.project || null,
            ttl_hours: Number(values.ttl), note: text});
    }
    await refresh("任务便笺已保存。");
}

async function canCloseInspector() {
    if (!dirtyEditor?.()) return true;
    return !!await ask("离开未保存的编辑", {
        description: "离开会丢弃本次未保存的编辑。",
        action: "丢弃", danger: true,
    });
}

async function closeInspector() {
    if (!await canCloseInspector()) return;
    inspectorRequest++;
    dirtyEditor = null;
    const trigger = inspectorItem?.trigger;
    inspectorItem = null;
    $("inspector").hidden = true;
    (trigger?.isConnected ? trigger : $("view")).focus({preventScroll: true});
}

async function inspect(item, trigger, startEditing = false) {
    if (!noteKey(item) || !await canCloseInspector()) return;
    dirtyEditor = null;
    const request = ++inspectorRequest;
    inspectorItem = {...item, trigger};
    const drawer = $("inspector");
    const header = el("header", "", "drawer-header");
    const title = el("h2", item.title ?? "记忆检查器");
    title.id = "inspector-title";
    title.tabIndex = -1;
    const close = button("关闭", closeInspector);
    header.append(title, close);
    const body = el("div", "正在读取…", "stack");
    drawer.replaceChildren(header, body);
    drawer.hidden = false;
    title.focus({preventScroll: true});
    try {
        const note = await fetchNote(item);
        if (request !== inspectorRequest) return;
        title.textContent = note.title;
        drawInspector(body, item, note, startEditing);
    } catch (error) {
        if (request === inspectorRequest) {
            body.classList.add("banner", "error");
            renderError(body, error);
        }
    }
}

function drawInspector(body, item, note, startEditing) {
    body.replaceChildren(decorate(note), el("p", note.path, "muted"));
    if (item.layer === "team") body.append(badge("团队只读", "warn"));
    const commands = addActions(body);
    const content = el("div", "", "stack");
    body.append(content);
    function showBody() {
        content.replaceChildren(previewMarkdown(note.body));
        const raw = el("details");
        raw.append(el("summary", "Markdown 原文"), el("pre", note.markdown, "markdown"));
        content.append(raw);
    }
    showBody();
    if (note.editable) commands.append(button("编辑 Markdown", startEditor));
    if (note.studio) commands.append(button("AI 协同修订", () => studio(item)));
    if (note.editable) commands.append(button("撤回", () => recall(note), "danger"));
    if (note.agent_visibility?.length) {
        const access = section("智能体可见性", body);
        table(access, ["智能体", "访问"], note.agent_visibility.map(row => [
            row.agent, badge(localized(ACCESS, row.access), row.access === "allow" ? "good" : row.access === "deny" ? "risk" : "warn"),
        ]));
    }
    const warnings = [...(note.anchor_missing ?? []), ...(note.anchor_invalid ?? [])];
    if (warnings.length) body.append(el("div", "锚点需要核对" + "\n" +
        warnings.map(string).join("\n"), "banner error"));
    const lineage = note.lineage ?? {};
    const paths = [
        ["上一个版本", lineage.supersedes],
        ["下一个版本", lineage.superseded_by],
        ["冲突条目", note.conflict_with],
        ["来源", lineage.source_path ? [{path: lineage.source_path}] : []],
        ["归档目标", lineage.archive_path ? [{path: lineage.archive_path}] : []],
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
        metadata.append(el("summary", "元数据字段"),
            details(Object.entries(note.frontmatter).filter(([key]) => !/(^|_)version$/i.test(key))));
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
        split.append(field("Markdown 正文", editor), preview);
        content.replaceChildren(banner, split);
        const redraw = () => preview.replaceChildren(previewMarkdown(editor.value));
        editor.addEventListener("input", redraw);
        redraw();
        dirtyEditor = () => editor.value !== current.body;
        let conflict = false;
        let busy = false;
        const saveDirect = button("直接保存修改", () => save("direct"), "primary");
        const propose = button("发起替代提案", () => save("supersede"));
        const compare = button("比对磁盘版本", async () => {
            const latest = await fetchNote(item);
            if (!latest.editable) throw new Error("磁盘版本已不可编辑。");
            if (!await ask("比对磁盘版本", {
                description: "你的编辑会保留。请合并差异后再保存。",
                content: diffView(ui, latest.body, editor.value),
                action: "更新基线并保留编辑",
            })) return;
            current = latest;
            conflict = false;
            banner.hidden = true;
            buttons();
        });
        const cancel = button("退出编辑", async () => {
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
            if (mode === "direct" && !await ask("确认直接修改正式记忆", {
                items: [current.title, current.path],
                description: "保存正文并刷新本地索引。",
                action: "保存正式记忆",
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
                await refresh(mode === "direct" ? "笔记已保存。" : "已创建替代提案。");
                await inspect(mode === "direct" ? item : result, inspectorItem?.trigger);
            } catch (error) {
                conflict = error.status === 409;
                banner.hidden = false;
                renderError(banner, error, conflict ? "本次编辑仍保留。" : "");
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
    if (!state.data || $("confirm-dialog").open || $("studio-dialog").open) return;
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
    ask("全局查找记忆", {content, action: null});
    search.focus();
}

function start() {
    document.documentElement.dataset.theme = preference("theme", "light") === "dark" ? "dark" : "light";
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
        $("theme").textContent = next === "dark" ? "切换浅色" : "切换深色";
        remember("theme", next);
    });
    window.addEventListener("keydown", event => {
        if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
            event.preventDefault();
            searchNotes();
        }
    });
    $("conflict-shortcut").addEventListener("click", () => openPage("conflicts", {allConflicts: true}));
    $("refresh").addEventListener("click", () => refresh("本地快照已刷新。"));
    $("search-notes").addEventListener("click", searchNotes);
    window.addEventListener("hashchange", () => openPage(location.hash.slice(1)));
    window.addEventListener("keydown", event => {
        if (event.key !== "Escape" || event.defaultPrevented || $("confirm-dialog").open || $("studio-dialog").open) return;
        if (!$("inspector").hidden) closeInspector();
        else if ($("navigation").dataset.open === "true") {
            $("menu-toggle").click();
            $("menu-toggle").focus();
        }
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
