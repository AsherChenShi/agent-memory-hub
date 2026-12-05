const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const viewType = "agent-memory-hub-console";
const inspectorType = "agent-memory-hub-inspector";
const source = readFileSync(path.join(__dirname, "../integrations/obsidian-plugin/main.js"), "utf8");
const turn = () => new Promise(resolve => setImmediate(resolve));

class Element {
    constructor(tag = "div", options = {}) {
        this.tag = tag;
        this.text = options.text ?? "";
        this.value = options.value ?? "";
        this.cls = options.cls ?? "";
        this.attr = { ...options.attr };
        this.children = [];
        this.listeners = {};
        this.dataset = {};
        this.scrollTop = 0;
        this.isConnected = true;
        this.style = {};
        this.ownerDocument = {
            createElementNS: (namespace, tag) => {
                assert.equal(namespace, "http://www.w3.org/2000/svg");
                return new Element(tag);
            },
        };
        this.classList = {
            toggle: (name, present) => {
                const classes = new Set(this.cls.split(" "));
                if (present) classes.add(name);
                else classes.delete(name);
                this.cls = [...classes].join(" ");
            },
        };
    }

    createEl(tag, options) {
        const child = new Element(tag, options);
        this.children.push(child);
        return child;
    }

    appendChild(child) { this.children.push(child); }
    createDiv(options) { return this.createEl("div", options); }
    addClass() {}
    setText(text) { this.text = text; this.empty(); }
    focus() { this.focused = true; }
    getClientRects() { return [{}]; }
    setCustomValidity(message) { this.invalid = message; }
    reportValidity() {}
    empty() { this.children.length = 0; }
    setAttribute(key, value) { this.attr[key] = value; }
    addEventListener(event, callback) { this.listeners[event] = callback; }
    dispatch(event, detail) { if (!this.disabled) this.listeners[event](detail); }
    get firstElementChild() { return this.children[0]; }
    get textContent() { return this.text + this.children.map(child => child.textContent).join(" "); }
    set innerHTML(_) { assert.fail("Vault content must be rendered as text"); }
    set outerHTML(_) { assert.fail("Vault content must be rendered as text"); }

    find(predicate) {
        if (predicate(this)) return this;
        for (const child of this.children) {
            const match = child.find(predicate);
            if (match) return match;
        }
    }

    click(label) {
        const button = this.find(node => node.tag === "button" && node.textContent.includes(label));
        assert.ok(button, label);
        button.dispatch("click");
    }
}

const privateNote = {
    id: "private", title: "私有记忆", path: "wiki/nodes/private.md", project: "test",
    sensitivity: "local-private", type: "knowledge_node", stale_group: "decay",
    stale_warning: { days_since: 100, threshold_days: 90 },
};
const proposal = {
    id: "proposal", proposal_key: "proposal", title: "<b>评审标题</b>", path: "inbox/proposals/proposal.md",
    project: "test", sensitivity: "project-public", type: "decision", approval_target: "wiki/decisions/proposal.md",
    proposed_by: "codex", summary: "<em>摘要文本</em>", similar: [privateNote], tier: "L2",
};
const capture = {
    id: "capture", title: "采集标题", path: "inbox/needs-review/capture.md", project: "other",
    sensitivity: "public", type: "knowledge_node", similar: [], source_id: "evidence", source_path: "sources/evidence.md",
};

function fixture() {
    const state = {
        calls: [], notices: [], links: [], views: {}, commands: {}, events: {}, inspections: {}, modal: null,
        conflicts: [], timeline: [],
        counts: { active: 1, proposals: 1, captures: 1, stale: 1, flagged: 1, by_sensitivity: { "local-private": 1 } },
        agents: [
            { id: "codex", max_sensitivity: "local-private", write_mode: "proposal_only" },
            { id: "chatgpt", max_sensitivity: "public", write_mode: "none" },
        ],
        exposure_by_agent: {
            codex: { allow_count: 0, reference_count: 1, deny_count: 0, items: [{ ...privateNote, access: "reference" }] },
            chatgpt: { allow_count: 0, reference_count: 0, deny_count: 1, items: [{ ...privateNote, access: "deny" }] },
        },
        active_memories: [privateNote], proposals: [proposal], captures: [capture],
        metrics: {
            total_recalled_entries: 546, helpful: 0, misleading: 0, misleading_recall_rate: 0, top_misleading: [],
            lifecycle_counts: { active: 12, superseded: 2, recalled: 1, rejected: 1 },
            churn_rate: 0.25, churn_rate_30d: 0.125,
            startup_sizes: {
                budget: { warn_lines: 180, warn_bytes: 18432, max_lines: 200, max_bytes: 25000 },
                files: [{ path: "exports/codex/AGENTS.md", level: "warning", lines: 190, bytes: 1000,
                    line_utilization: .95, byte_utilization: .04 }],
            },
        },
        renewal: {
            last_validated_at: "2026-12-03", preview_revision: "a".repeat(64),
            eligible: [{ id: privateNote.id, path: privateNote.path, recall_count: 3, helpful: 1 }],
            updated_paths: [],
        },
        lineage: { supersessions: [], evidence: [{
            node_path: capture.path, node_title: capture.title, source_path: capture.source_path, source_title: "原始证据",
        }], nodes: {
            [capture.path]: { title: capture.title, path: capture.path, layer: "capture", summary: "采集片段" },
            [capture.source_path]: { title: "原始证据", path: capture.source_path, layer: "source", summary: "来源正文" },
        }, edges: [{ from: capture.source_path, to: capture.path, kind: "slice", label: "拆解切片", label_en: "Extracted into" }] },
        generated_at: "2026-01-01T00:00:00Z", vault_status: { views_synced: true },
        telemetry: { source_notes: 7, packs_by_agent: { codex: 4, gemini_cli: 2 },
            dashboard_updated_at: "2026-01-01T00:15:00Z" },
    };
    class Plugin {
        registerView(type, build) { state.views[type] = build; }
        addRibbonIcon(icon, title, open) { state.ribbon = open; }
        addCommand(command) { state.commands[command.id] = command; }
        addStatusBarItem() { return state.status = new Element(); }
        registerEvent(ref) { assert.ok(ref); }
        registerObsidianProtocolHandler(action, handler) {
            assert.equal(action, "agent-memory-hub");
            state.protocol = handler;
        }
    }
    class ItemView {
        constructor(leaf) { this.leaf = leaf; this.app = app; this.contentEl = new Element(); }
    }
    class MarkdownView {
        constructor(file) { this.file = typeof file === "string" ? { path: file } : file; }
    }
    class Modal {
        constructor() { this.contentEl = new Element(); }
        setTitle(title) { this.title = title; }
        open() { state.modal = this; this.onOpen(); }
        close() { state.modal = null; this.onClose(); }
    }
    class Notice {
        constructor(message) { state.notices.push(message); }
    }
    const leaves = [];
    const workspace = {
        on: (event, callback) => {
            state.events[event] = callback;
            return { event };
        },
        onLayoutReady: callback => { state.ready = callback; },
        getActiveViewOfType: type => state.activeLeaf?.view instanceof type ? state.activeLeaf.view : null,
        getLeavesOfType: type => leaves.filter(leaf => leaf.type === type),
        getRightLeaf: () => workspace.getLeaf("right"),
        getLeaf: where => {
            const leaf = {
                where,
                getViewState: () => ({ type: leaf.type }),
                setViewState: async ({ type }) => {
                    leaf.type = type;
                    if (state.views[type]) {
                        leaf.view = state.views[type](leaf);
                        if (type === viewType) state.view = leaf.view;
                        if (type === inspectorType) state.inspector = leaf.view;
                        await leaf.view.onOpen();
                    }
                },
            };
            leaves.push(leaf);
            return leaf;
        },
        setActiveLeaf: leaf => {
            state.activeLeaf = leaf;
            return state.events["active-leaf-change"]?.(leaf);
        },
        revealLeaf: async leaf => workspace.setActiveLeaf(leaf),
        openLinkText: async (...args) => { state.links.push(args); },
    };
    state.activateNote = file => workspace.setActiveLeaf({ view: new MarkdownView(file) });
    const app = {
        vault: { adapter: { getBasePath: () => "/vault with spaces" }, getAbstractFileByPath: file => ({ path: file }) },
        workspace,
        commands: { executeCommandById: command => {
            assert.equal(command, "graph:open");
            state.activeLeaf.type = "graph";
        } },
    };
    let module = { exports: {} };
    const preferences = new Map();
    runInNewContext(source, {
        module, process,
        localStorage: {
            getItem: key => key === "language" ? state.hostLanguage ?? null : preferences.get(key) ?? null,
            setItem: (key, value) => preferences.set(key, value),
        },
        require: name => {
            const modules = {
                obsidian: { Plugin, ItemView, MarkdownView, Modal, Notice, setIcon() {},
                    getLanguage: () => state.hostLanguage, moment: { locale: () => "en" } },
                fs: { accessSync() {}, constants: { X_OK: 1 } },
                path,
                child_process: { execFile: (program, args, options, callback) => {
                    const call = { program, args: Array.from(args), options };
                    state.calls.push(call);
                    const reply = result => queueMicrotask(() => callback(null, JSON.stringify(result), ""));
                    const fail = message => queueMicrotask(() => callback(
                        new Error("CLI exited"), JSON.stringify({ error: message }), "",
                    ));
                    const command = args.slice(1);
                    if (command.includes("--input")) {
                        return { stdin: {
                            on: (event, listener) => assert.equal(event, "error"),
                            end: (input, encoding) => {
                                assert.equal(encoding, "utf8");
                                call.stdin = input;
                                assert.ok(state.studioCommand?.(command, reply, fail, JSON.parse(input)), command.join(" "));
                            },
                        } };
                    }
                    if (state.studioCommand?.(command, reply, fail)) return;
                    if (args[1] === "obsidian" && args[2] === "simulate-pack") {
                        reply(args.includes("--delegation-sensitivity") ? state.delegatedPack : state.pack);
                        return;
                    }
                    if (args[1] === "obsidian" && args[2] === "inspect") {
                        const result = state.inspections[args[3]] || { found: false };
                        if (state.deferInspection) state.deferInspection(args[3], () => reply(result));
                        else reply(result);
                        return;
                    }
                    if (args[1] === "conflicts" && args[2] === "resolve") {
                        state.proposals.push({ ...proposal, id: "resolution", title: "待审批的冲突裁决" });
                        reply({ proposal_id: "resolution", path: "inbox/proposals/resolution.md" });
                        return;
                    }
                    if (args[1] === "hygiene" && args[2] === "feedback") {
                        const item = state.active_memories.find(entry => entry.id === args[3])
                            || state.metrics.auto_suppressed_from_pack?.find(entry => entry.id === args[3]);
                        const signal = args[4] === "--helpful" ? "helpful" : args[5];
                        item.feedback ||= { helpful: 0, misleading: 0 };
                        item.feedback[signal]++;
                        state.metrics[signal]++;
                        if (signal === "helpful") {
                            state.metrics.auto_suppressed_from_pack =
                                state.metrics.auto_suppressed_from_pack?.filter(entry => entry.id !== item.id);
                        }
                        if (item.feedback.misleading) {
                            state.metrics.top_misleading = [{ id: item.id, misleading: item.feedback.misleading, recalls: 4 }];
                        }
                        state.metrics.misleading_recall_rate = state.metrics.misleading
                            / (state.metrics.helpful + state.metrics.misleading);
                        const demoted = item.feedback.misleading >= 2;
                        reply({ ok: true, id: item.id, ...item.feedback, demoted });
                        return;
                    }
                    if (args[1] === "hygiene" && args[2] === "auto-feedback") {
                        if (args.includes("--apply")) assert.equal(args[5], state.episode.preview_revision);
                        reply({ ...state.episode, applied: args.includes("--apply") });
                        return;
                    }
                    if (args[1] === "evolve" && args[2] === "renew") {
                        if (args.includes("--apply")) {
                            if (state.renewalChanged) {
                                fail("Renewal candidates changed. Preview again before applying.");
                                return;
                            }
                            state.active_memories = state.active_memories.map(note => ({
                                ...note, stale_warning: null,
                            }));
                            reply({ ...state.renewal, updated_paths: [privateNote.path], applied: true });
                        } else reply(state.renewal);
                        return;
                    }
                    if (args[1] === "memory" && args[2] === "recall") {
                        state.active_memories = state.active_memories.filter(note => note.id !== args[3]);
                        state.metrics.lifecycle_counts.recalled++;
                        reply({ recalled: args[3], status: "recalled" });
                        return;
                    }
                    if (args[1] === "proposals") {
                        state.proposals = args[2] === "approve-batch"
                            ? state.proposals.filter(item => item.tier !== "L1") : [];
                        state.counts.proposals = state.proposals.length;
                    }
                    const { counts, agents, exposure_by_agent, active_memories, proposals, captures,
                        lineage, generated_at, vault_status, emergency, conflicts, timeline, overlay } = state;
                    const action_summary = {
                        pending_by_tier: Object.fromEntries(["L1", "L2", "L3"].map(
                            tier => [tier, proposals.filter(item => item.tier === tier).length])),
                        conflicts_count: conflicts.length, flagged_count: counts.flagged,
                        emergency_mode: emergency?.mode || "normal",
                    };
                    const { helpful, misleading, auto_suppressed_from_pack, recent_auto_feedback, top_misleading } = state.metrics;
                    const diagnostics = {
                        ...(!state.metricsError && {
                            recall_state: state.metrics.recall_state || "pack",
                            feedback_counts: { helpful, misleading, verified: state.metrics.verified ?? 0 },
                            feedback_state: misleading ? "misleading" : helpful ? "helpful" : "unobserved",
                            followup_reads_observed: Boolean(state.metrics.followup_gets),
                            auto_suppressed_from_pack, evidence_stories: recent_auto_feedback, top_misleading,
                            recent_lifecycle_changes: state.metrics.churn_rate_30d > 0,
                            startup_state: state.metrics.startup_state || "warning",
                            startup_warnings: state.metrics.startup_sizes.files.filter(file => file.level !== "ok"),
                        }),
                        error: state.metricsError,
                    };
                    reply({
                        counts, agents, exposure_by_agent, active_memories, proposals, captures,
                        lineage, generated_at, vault_status, emergency, action_summary, conflicts, timeline, overlay, diagnostics, telemetry: state.telemetry,
                    });
                } },
            };
            assert.ok(name in modules, name);
            return modules[name];
        },
    });
    const plugin = new module.exports();
    plugin.app = app;
    return { state, plugin, workspace };
}

async function openConsole(setup = () => {}, initialTab = "review") {
    const { state, plugin, workspace } = fixture();
    setup(state, plugin);
    await plugin.onload();
    state.ready();
    await turn();
    if (initialTab === "review") state.view.contentEl.click(plugin.uiLocale === "en" ? "Review desk" : "待审审批台");
    return { state, root: state.view.contentEl, workspace };
}

test("health diagnosis refreshes after feedback from the palette, panel and Inspector", async () => {
    const legacy = { ...privateNote, id: "profile/Legacy profile.md", path: "profile/Legacy profile.md",
        title: "Legacy profile", stale_group: "protected" };
    const { state, root } = await openConsole(state => {
        state.active_memories = [privateNote, legacy];
        state.inspections[legacy.path] = inspection(legacy);
    });
    await state.activateNote(legacy.path);
    await state.commands["open-health-maintenance"].callback();
    await turn();
    for (const label of ["总体运行态势诊断", "上下文自动降噪", "自动召回反馈与实测证据流", "知识保鲜、待审积压与启动安全",
        "排序保护的规则与偏好", "超期的事实与推断记忆", "接近宿主读取上限", "尚无反馈", "自动反馈已就绪"]) {
        assert.ok(root.textContent.includes(label), label);
    }
    root.find(node => node.cls === "amh-note-override").click("人工确认有效");
    await turn();
    assert.match(root.textContent, /记录有用反馈/);
    assert.doesNotMatch(root.textContent, /尚无反馈/);

    await state.activateNote(legacy.path);
    await state.commands["flag-active-memory-helpful"].callback();
    assert.match(root.textContent, /记录有用反馈/);
    await state.commands["flag-active-memory-misleading"].callback();
    assert.match(root.textContent, /已有误导反馈/);
    await state.commands["open-inspector-sidebar"].callback();
    await turn();
    state.inspector.contentEl.click("👎 误导");
    await turn();
    assert.match(root.textContent, /已有误导反馈/);
    assert.equal(root.find(node => node.tag === "progress" || node.tag === "canvas" || node.cls.includes("amh-kpi")), undefined);
    const top = root.find(node => node.tag === "details" && node.textContent.includes("待核对的误导反馈"));
    top.click("Legacy profile");
    assert.deepEqual(state.links.at(-1), [legacy.path, "", "split"]);
    assert.equal(state.modal, null);
    assert.deepEqual(commands(state).filter(args => args[1] === "feedback"), [
        ["hygiene", "feedback", legacy.id, "--signal", "helpful", "--json"],
        ["hygiene", "feedback", legacy.id, "--signal", "helpful", "--json"],
        ["hygiene", "feedback", legacy.id, "--signal", "misleading", "--json"],
        ["hygiene", "feedback", legacy.id, "--signal", "misleading", "--json"],
    ]);
});

test("health renders verified evidence and low utility, and applies only a previewed episode revision", async () => {
    const evidence = "Regression test confirmed the path.";
    const { state, root } = await openConsole(state => {
        Object.assign(state.metrics, {
            human_helpful: 1, human_misleading: 0, agent_verified_helpful: 3, agent_verified_misleading: 1, followup_gets: 2,
            recent_auto_feedback: [{ ...privateNote, verdict: "helpful", agent: "codex", evidence,
                signal_source: "agent_verified" }],
            auto_suppressed_from_pack: [{
                id: "policies/fixture.yaml", path: "policies/fixture.yaml", title: "Ignored reference",
                reasons: { blind_reference: { codex: 7 } },
            }],
        });
        state.episode = { candidates: [{ memory_id: privateNote.id, verdict: "helpful", evidence }],
            preview_revision: "c".repeat(64) };
    });
    await state.commands["open-health-maintenance"].callback();
    await turn();
    assert.match(root.textContent, /私有记忆.*codex 的实测验证表明，这条记忆有效/);
    assert.match(root.textContent, /已记录召回后的授权深读信号/);
    assert.ok(root.textContent.includes(evidence));
    const story = root.find(node => node.cls === "amh-story" && node.textContent.includes("Ignored reference"));
    assert.match(story.textContent, /反复收到脱敏占位符.*已自动静默 · 保留按需检索/);
    buttonNamed(story, "Ignored reference").dispatch("click");
    assert.deepEqual(state.links.at(-1), ["policies/fixture.yaml", "", "split"]);
    story.click("恢复默认注入");
    await turn();
    assert.deepEqual(commands(state).slice(-2), [
        ["hygiene", "feedback", "policies/fixture.yaml", "--helpful", "--json"], ["obsidian", "data"],
    ]);
    assert.doesNotMatch(root.textContent, /Ignored reference/);
    assert.match(root.textContent, /当前没有达到自动降噪条件/);
    root.click("人工标记误导");
    await turn();
    assert.ok(commands(state).some(args => args.join(" ") ===
        `hygiene feedback ${privateNote.id} --signal misleading --json`));
    root.click("预览历史会话自动归因");
    await turn();
    assert.match(root.textContent, /以下验证结果已归因到具体笔记/);
    root.click("确认应用会话反馈");
    await turn();
    assert.deepEqual(commands(state).filter(args => args[1] === "auto-feedback"), [
        ["hygiene", "auto-feedback", "--json"],
        ["hygiene", "auto-feedback", "--apply", "--if-preview", state.episode.preview_revision, "--json"],
    ]);
});

test("health remains actionable when metrics fail and renewals require a successful preview and confirmation", async () => {
    const { state, root } = await openConsole(state => { state.metricsError = "Metrics unavailable"; });
    await state.commands["open-health-maintenance"].callback();
    await turn();
    assert.match(root.textContent, /Metrics unavailable/);
    assert.match(root.textContent, /前往待审审批台/);
    assert.doesNotMatch(root.textContent, /确认应用续期/);
    root.click("预览安全续期");
    await turn();
    assert.match(root.textContent, /可续期至验证日期.*已积累足够的召回与有用反馈/);
    assert.deepEqual(commands(state).filter(args => args[0] === "evolve"), [["evolve", "renew", "--json"]]);

    state.renewalChanged = true;
    root.click("确认应用续期");
    await turn();
    assert.match(root.textContent, /Preview again before applying/);
    assert.doesNotMatch(root.textContent, /确认应用续期/);
    assert.ok(!commands(state).some(args => args[1] === "sync"));

    state.renewalChanged = false;
    state.metricsError = null;
    root.click("预览安全续期");
    await turn();
    buttonNamed(root, "确认应用续期").dispatch("click");
    await turn();
    assert.deepEqual(commands(state).slice(-3), [
        ["evolve", "renew", "--apply", "--if-preview", "a".repeat(64), "--json"],
        ["obsidian", "sync"], ["obsidian", "data"],
    ]);
    assert.match(root.textContent, /巡检范围内没有超期记忆/);
    assert.ok(state.notices.includes("已应用安全续期"));
});

test("health triage gates approval, rejection and recall, validates inputs, and syncs after mutations", async () => {
    const badNote = { ...privateNote, id: "--unsafe", path: "wiki/nodes/unsafe.md", title: "Invalid ID" };
    const escapedNote = { ...privateNote, id: "escaped", path: "wiki/../sources/escaped.md", title: "Invalid path" };
    const badProposal = { ...proposal, proposal_key: "invalid/../proposal", title: "Invalid proposal" };
    const { state, root } = await openConsole(state => {
        state.active_memories = [privateNote, badNote, escapedNote];
        state.proposals = [proposal, badProposal];
        state.inspections[badNote.path] = inspection(badNote);
    });
    await state.commands["open-health-maintenance"].callback();
    await turn();
    for (const title of [badNote.title, escapedNote.title, badProposal.title]) {
        const row = root.find(node => node.cls === "amh-health-row" && node.textContent.includes(title));
        assert.equal(row.find(node => node.tag === "button" && /批准|驳回|撤回|预览/.test(node.text)), undefined);
    }
    await state.activateNote(badNote.path);
    const count = commands(state).length;
    await state.commands["flag-active-memory-helpful"].callback();
    assert.deepEqual(commands(state).slice(count), [["obsidian", "inspect", badNote.path, "--json"]]);
    root.click("打开待审表");
    assert.deepEqual(state.links.at(-1), ["obsidian/Review-Inbox.base", "", "split"]);

    const queue = () => root.find(node => node.tag === "details" && node.textContent.includes("待审提案"));
    const start = commands(state).length;
    queue().click("批准");
    state.modal.contentEl.click("取消");
    assert.equal(commands(state).length, start);
    queue().click("批准");
    state.modal.contentEl.click("确认批准");
    await turn();
    assert.deepEqual(commands(state).slice(start, start + 2), [
        ["proposals", "approve", "proposal", "--by", "obsidian_ui", "--exact"], ["obsidian", "sync"],
    ]);

    state.proposals = [proposal];
    root.click("刷新数据");
    await turn();
    const reason = '--retired `echo example` "literal"';
    for (const [control, confirm, args] of [
        [() => queue().click("驳回"), "确认驳回", ["proposals", "reject", "proposal", `--reason=${reason}`, "--exact"]],
        [() => root.click("撤回"), "确认撤回", ["memory", "recall", privateNote.id, `--reason=${reason}`, "--json"]],
    ]) {
        const before = commands(state).length;
        control();
        const dialog = state.modal.contentEl;
        const input = dialog.find(node => node.tag === "textarea");
        for (const invalid of [" ", "invalid\u0000reason", "x".repeat(2001)]) {
            input.value = invalid;
            dialog.click(confirm);
            assert.ok(input.invalid);
            assert.equal(commands(state).length, before);
        }
        input.value = reason;
        input.dispatch("input");
        dialog.click(confirm);
        await turn();
        assert.deepEqual(commands(state).slice(before), [
            args, ["obsidian", "sync"], ["obsidian", "data"],
        ]);
    }
    assert.doesNotMatch(root.textContent, /私有记忆/);
    assert.ok(state.calls.every(call => call.options.shell === undefined && Array.isArray(call.args)));
});

test("loads a native console, opens notes in splits and renders vault markup as text", async () => {
    const { state, root, workspace } = await openConsole(undefined, "overview");
    assert.match(root.textContent, /COMMAND CONSOLE.*Agent Memory Hub/);
    assert.equal(state.view.tab, "overview");
    assert.ok(root.find(node => node.cls === "amh-kpis"));
    root.click("待审审批台");
    assert.equal(root.find(node => node.tag === "h1").text, "待审审批台");
    assert.equal(root.find(node => node.cls === "amh-kpis"), undefined);
    assert.equal(root.find(node => node.attr["aria-current"] === "page").text, "待审审批台");
    assert.ok(root.find(node => node.tag === "h3" && node.text === proposal.title));
    assert.ok(root.find(node => node.tag === "p" && node.text === proposal.summary));
    assert.equal(root.find(node => node.tag === "b" || node.tag === "em"), undefined);
    const [call] = state.calls;
    assert.equal(call.program, "/usr/bin/python3");
    assert.deepEqual(call.args, ["/vault with spaces/bin/agent-memory-cli", "obsidian", "data"]);
    assert.equal(call.options.cwd, "/vault with spaces");
    assert.ok(call.options.env.PATH.startsWith("/opt/homebrew/bin:/usr/local/bin:/usr/bin:"));
    assert.equal(call.options.env.LC_ALL, "en_US.UTF-8");
    assert.equal(call.options.shell, undefined);
    root.click("查看原文件");
    assert.deepEqual(state.links[0], [proposal.path, "", "split"]);
    await state.ribbon();
    await state.commands["open-governance-console"].callback();
    await state.protocol({ graph: "1" });
    assert.equal(workspace.getLeavesOfType(viewType).length, 1);
    assert.equal(workspace.getLeavesOfType("graph")[0].where, "split");
    buttonNamed(root, "总览").dispatch("click");
    root.click("打开关系图谱");
    await turn();
    assert.equal(workspace.getLeavesOfType("graph").length, 1);
});

test("filters proposals, switches Agent access, and follows evidence links", async () => {
    const { state, root } = await openConsole();
    const queue = () => root.find(node => node.cls === "amh-master-pane");
    const search = root.find(node => node.attr.type === "search");
    search.value = "no matching content";
    search.dispatch("input");
    assert.doesNotMatch(queue().textContent, /评审标题/);
    search.value = "评审标题";
    search.dispatch("input");
    assert.match(queue().textContent, /评审标题/);
    root.click("local-private");
    assert.doesNotMatch(queue().textContent, /评审标题/);
    root.find(node => node.tag === "button" && node.text === "全部").dispatch("click");
    search.value = "";
    search.dispatch("input");
    root.click("外部采集 Captures");
    root.click("打开原始来源");
    assert.deepEqual(state.links[0], [capture.source_path, "", "split"]);
    root.click("Agent 暴露面模拟器");
    assert.match(root.textContent, /引用级保护/);
    root.click("chatgpt");
    assert.match(root.textContent, /已拦截隐身/);
    root.click("仅引用保护");
    assert.doesNotMatch(root.textContent, /私有记忆/);
    root.click("正式记忆巡检");
    root.click("仅看超期预警");
    assert.match(root.textContent, /超期 · 100 天/);
    root.click("记忆血缘与演进");
    root.click("原始证据");
    assert.deepEqual(state.links[1], [capture.source_path, "", "split"]);
});

test("shows a starter pack badge only for active memories with a pack ID", async () => {
    const { state, root } = await openConsole();
    state.active_memories.push({
        ...privateNote, id: "starter", title: "Starter guardrail", pack_id: "multi-agent-guardrails",
    });
    root.click("刷新数据");
    await turn();
    root.click("正式记忆巡检");
    root.click("仅看超期预警");
    const starter = root.find(node => node.tag === "button" && node.textContent.includes("Starter guardrail"));
    const ordinary = root.find(node => node.tag === "button" && node.textContent.includes(privateNote.title));
    assert.equal(starter.find(node => node.text === "pack:multi-agent-guardrails").tag, "span");
    assert.doesNotMatch(ordinary.textContent, /pack:/);
});

test("renders red hygiene badges and records both feedback signals through the CLI", async () => {
    const { state, root } = await openConsole();
    const anchor = "src/<img onerror=example>.py";
    const id = "review-example";
    state.active_memories = [
        { ...privateNote, id, anchor_missing: [anchor], feedback: { helpful: 4, misleading: 1 }, flagged: true },
        { ...privateNote, id: "healthy", title: "正常记忆", stale_warning: null, flagged: false },
    ];
    root.click("刷新数据");
    await turn();
    root.click("正式记忆巡检");
    root.click("仅看异常");
    assert.doesNotMatch(root.textContent, /正常记忆/);
    assert.equal(root.find(node => node.tag === "span" && node.text === "锚点缺失").dataset.tone, "deny");
    assert.ok(root.find(node => node.tag === "code" && node.text === anchor));
    assert.equal(root.find(node => node.tag === "img"), undefined);
    assert.doesNotMatch(root.textContent, /多次误导已降权/);
    const firstFeedbackCall = state.calls.length;

    root.click("👍 有用");
    await turn();
    assert.match(root.textContent, /有用 5 · 误导 1/);
    root.click("👎 误导");
    await turn();
    assert.equal(root.find(node => node.tag === "span" && node.text === "多次误导已降权").dataset.tone, "deny");
    assert.match(root.textContent, /有用 5 · 误导 2/);
    assert.deepEqual(state.calls.slice(firstFeedbackCall).map(call => call.args.slice(1)), [
        ["hygiene", "feedback", id, "--signal", "helpful", "--json"],
        ["obsidian", "data"],
        ["hygiene", "feedback", id, "--signal", "misleading", "--json"],
        ["obsidian", "data"],
    ]);
    assert.ok(state.calls.slice(firstFeedbackCall).every(call => call.options.shell === undefined));
    assert.deepEqual(state.notices, ["已记录有用反馈", "已记录误导反馈"]);
    assert.equal(state.links.length, 0);
});

test("approves only after the second click and refreshes the proposal list", async () => {
    const { state, root } = await openConsole();
    root.click("批准入库");
    assert.match(state.modal.contentEl.textContent, /wiki\/decisions\/proposal\.md/);
    assert.equal(state.calls.length, 1);
    state.modal.contentEl.click("取消");
    assert.equal(state.calls.length, 1);
    root.click("批准入库");
    state.modal.contentEl.click("确认批准");
    await turn();
    assert.deepEqual(state.calls[1].args.slice(1), ["proposals", "approve", "proposal", "--by", "obsidian_ui", "--exact"]);
    assert.deepEqual(state.calls[2].args.slice(1), ["obsidian", "data"]);
    assert.doesNotMatch(root.textContent, /评审标题/);
    assert.ok(state.notices.includes("已批准入库"));
});

test("high-risk entry points open L3 with readable evidence and cancellation restores the same review", async () => {
    const first = {
        ...proposal, id: "high-first", title: "高风险提案甲", tier: "L3",
        proposal_key: "high-first", path: "inbox/proposals/high-first.md", approval_target: "wiki/decisions/high-first.md",
        evidence: [{ title: "决策原始凭据", path: "sources/review.md" }, { title: "session:event", path: null }],
    };
    const second = {
        ...first, id: "high-second", title: "高风险提案乙", proposal_key: "high-second", path: "inbox/proposals/high-second.md",
        approval_target: "wiki/decisions/high-second.md",
    };
    const { root, state } = await openConsole(state => state.proposals.push(first, second));
    const list = () => root.find(node => node.cls === "amh-master-list");
    const detail = () => root.find(node => node.cls === "amh-detail-pane");
    const search = root.find(node => node.tag === "input" && node.attr.type === "search");
    search.value = "隐藏所有条目";
    search.dispatch("input");
    assert.equal(list().children.length, 0);
    buttonNamed(root, "总览").dispatch("click");
    root.click("审查高风险提案 · 2 条");
    assert.equal(root.find(node => node.attr["aria-pressed"] === "true" && node.text === "L3 · 高风险 (2)").tag, "button");
    assert.deepEqual(list().children.map(row => row.firstElementChild.text), [first.title, second.title]);
    assert.match(detail().textContent, /批准后写入.*wiki\/decisions\/high-first\.md.*来源证据.*决策原始凭据.*未关联本地笔记/);
    assert.match(detail().textContent, /相似记忆.*私有记忆/);
    assert.equal(detail().find(node => node.text === "session:event（未关联本地笔记）").tag, "span");
    detail().click("决策原始凭据");
    assert.deepEqual(state.links.at(-1), ["sources/review.md", "", "split"]);

    list().children[1].dispatch("click");
    const approve = detail().find(node => node.text === "✓ 批准入库");
    approve.dispatch("click");
    assert.match(state.modal.contentEl.textContent, /高风险提案乙.*L3 · 高风险.*wiki\/decisions\/high-second\.md/);
    assert.ok(state.modal.contentEl.find(node => node.text === "取消").focused);
    state.modal.contentEl.click("取消");
    await turn();
    assert.equal(state.modal, null);
    assert.ok(approve.focused);
    assert.equal(list().children[1].attr["aria-pressed"], "true");
    assert.match(detail().textContent, /高风险提案乙/);
    assert.deepEqual(commands(state), [["obsidian", "data"]]);

    root.click("全部级别");
    assert.equal(list().children.length, 3);
    root.click("健康与维护");
    await state.status.click("审查高风险提案 · 2 条");
    await turn();
    assert.deepEqual(list().children.map(row => row.firstElementChild.text), [first.title, second.title]);
    assert.equal(list().children[1].attr["aria-pressed"], "true");
});

test("rejects with an explicit reason and refreshes the Markdown and console views", async () => {
    const { state, root } = await openConsole();
    root.click("✕ 驳回");
    const dialog = state.modal.contentEl;
    const input = dialog.find(node => node.tag === "textarea");
    input.value = "  ";
    dialog.click("确认驳回");
    assert.equal(state.calls.length, 1);
    assert.ok(input.invalid);
    const reason = '--review note with spaces and "quotes"';
    input.value = reason;
    input.dispatch("input");
    dialog.click("确认驳回");
    await turn();
    assert.deepEqual(state.calls.slice(1).map(call => call.args.slice(1)), [
        ["proposals", "reject", "proposal", `--reason=${reason}`, "--exact"],
        ["obsidian", "sync"],
        ["obsidian", "data"],
    ]);
    assert.doesNotMatch(root.textContent, /评审标题/);
});

test("surfaces emergency state in the console header and labels proposal tiers", async () => {
    const { state, root } = await openConsole(state => {
        state.emergency = { mode: "restricted", reason: "<b>local incident</b>" };
        state.proposals.push({ ...proposal, id: "strict", tier: "L3" });
    });
    const alert = () => root.find(node => node.cls === "amh-emergency");
    assert.equal(root.firstElementChild.firstElementChild.cls, "amh-console-header");
    assert.match(root.textContent, /访问受限/);
    assert.equal(alert().attr.role, "alert");
    assert.equal(alert().dataset.tone, "reference");
    assert.match(alert().textContent, /restricted.*<b>local incident<\/b>/);
    assert.equal(root.find(node => node.cls === "amh-badge" && node.text === "L2").dataset.tone, "reference");
    assert.equal(root.find(node => node.cls === "amh-badge" && node.text === "L3").dataset.tone, "deny");
    assert.ok(root.find(node => node.tag === "button" && node.text.includes("批量批准 L1")).disabled);
    state.emergency = { mode: "shutdown" };
    root.click("刷新数据");
    await turn();
    assert.equal(alert().dataset.tone, "deny");
    assert.match(alert().textContent, /shutdown/);
    state.emergency = { mode: "normal" };
    root.click("刷新数据");
    await turn();
    assert.equal(alert(), undefined);
});

test("batch approval shows the full queue scope, titles and IDs before explicit confirmation", async () => {
    const { state, root } = await openConsole(state => {
        state.proposals.push({ ...proposal, id: "first-l1", tier: "L1", title: "第一项" },
            { ...proposal, id: "second-l1", tier: "L1", title: "第二项" });
    });
    assert.equal(root.find(node => node.cls === "amh-badge" && node.text === "L1").dataset.tone, "allow");
    root.click("⚡ 批量批准 L1");
    assert.match(state.modal.contentEl.textContent, /确认时.*整个待审队列.*当前预览 2 条 L1.*筛选隐藏的条目.*第一项.*first-l1.*第二项.*second-l1/);
    assert.deepEqual(state.calls.map(call => call.args.slice(1)), [["obsidian", "data"]]);
    state.modal.contentEl.click("取消");
    assert.equal(state.calls.length, 1);
    root.click("⚡ 批量批准 L1");
    state.modal.contentEl.click("确认批量批准");
    await turn();
    assert.deepEqual(state.calls.slice(1).map(call => call.args.slice(1)), [
        ["proposals", "approve-batch", "--tier", "L1", "--confirmed", "--by", "obsidian_ui", "--json"],
        ["obsidian", "data"],
    ]);
    assert.ok(state.notices.includes("L1 批量审批已完成"));
    assert.ok(root.find(node => node.tag === "button" && node.text.includes("批量批准 L1")).disabled);
    assert.deepEqual(state.proposals.map(item => item.tier), ["L2"]);
});

const leftPeer = {
    id: "left", path: "wiki/nodes/left.md", title: "左侧条目", authority_level: "inferred",
    updated_at: "2026-01-02", summary: "左侧摘要", body_preview: "<img src=example>",
};
const rightPeer = {
    id: "right", path: "wiki/nodes/right.md", title: "右侧条目", authority_level: "inferred",
    updated_at: "2026-01-03", summary: "右侧摘要", body_preview: "右侧正文",
};
const conflict = { topic_key: "review:defaults", scope: "project", project: "test", items: [leftPeer, rightPeer] };

test("instruments distinguish a missing sample from a real zero and use snapshot totals", async () => {
    const { state, root } = await openConsole(state => {
        state.proposals = [];
        state.captures = [];
        state.active_memories = [];
    }, "overview");
    const gauges = () => root.find(node => node.cls === "amh-gauges").children;
    const tiles = () => root.find(node => node.cls === "amh-kpis").children;
    assert.equal(tiles().length, 4);
    assert.ok(tiles().every(tile => tile.find(node => node.cls === "amh-kpi-value").text === "0"));
    assert.ok(gauges().every(gauge => gauge.textContent.includes("无样本") && !gauge.find(node => node.tag === "circle")));
    assert.match(root.textContent, /收件箱暂无待审项/);
    assert.equal(root.find(node => node.tag === "time" && node.attr.datetime === state.telemetry.dashboard_updated_at).tag, "time");

    state.proposals = [proposal];
    state.active_memories = [{ ...privateNote, flagged: true }];
    state.metrics.helpful = 2;
    state.metrics.misleading = 1;
    state.metrics.verified = 1;
    root.click("刷新数据");
    await turn();
    assert.match(gauges()[0].attr["aria-label"], /0%.*0 \/ 1/);
    assert.match(gauges()[2].attr["aria-label"], /66.7%.*2 \/ 3/);
    assert.ok(gauges()[2].find(node => node.tag === "circle"));
    assert.match(gauges()[3].attr["aria-label"], /0%.*0 \/ 1/);
    const verification = root.find(node => node.tag === "section" && node.firstElementChild.text === "证据与反馈");
    assert.match(verification.textContent, /有用 2.*误导 1.*实测反馈 1/);
});

test("cockpit drill-down opens the selected queue card, location filters and agent access", async () => {
    const highRisk = { ...proposal, id: "strict", title: "高风险样本", tier: "L3" };
    const { state, root } = await openConsole(state => {
        state.proposals = [proposal, highRisk];
        state.active_memories = [{ ...privateNote, topic_key: "topic:a" }, {
            ...privateNote, id: "other-note", topic_key: "topic:b", project: "others", title: "另一项目",
        }];
        state.conflicts = [conflict];
    }, "overview");
    const header = () => root.find(node => node.cls === "amh-console-header");
    assert.equal(state.view.root.firstElementChild, header());
    const list = root.find(node => node.cls === "amh-queue-peek");
    assert.match(list.firstElementChild.textContent, /L3.*高风险样本/);
    list.click("高风险样本");
    assert.equal(state.view.queue, "proposals");
    assert.equal(state.view.reviewQueues.proposals.selectedId, "strict");
    assert.equal(state.view.reviewDetailOpen, true);
    assert.ok(header());
    assert.equal(root.find(node => node.cls === "amh-split-layout").dataset.view, "detail");
    assert.ok(state.view.reviewDetailHeading.focused);

    buttonNamed(root, "总览").dispatch("click");
    root.find(node => node.tag === "section" && node.firstElementChild.text === "记忆分布").click("主题");
    root.click("topic:a");
    assert.equal(state.view.activeFilters.topic, "topic:a");
    assert.doesNotMatch(root.textContent, /另一项目/);

    buttonNamed(root, "总览").dispatch("click");
    root.click("codex");
    assert.equal(state.view.tab, "exposure");
    assert.equal(state.view.agent, "codex");
    assert.equal(state.view.root.firstElementChild, header());
    buttonNamed(root, "总览").dispatch("click");
    root.click("冲突待裁决");
    assert.match(root.textContent, /左侧摘要/);
});

test("the cockpit inherits the host theme and adds only local accent variables", async () => {
    const { root } = await openConsole(undefined, "overview");
    assert.equal(root.dataset.palette, undefined);
    assert.equal(root.find(node => node.attr["aria-label"] === "跟随 Obsidian 主题"), undefined);
    const css = readFileSync(path.join(__dirname, "../integrations/obsidian-plugin/styles.css"), "utf8");
    const cockpit = css.slice(css.indexOf("/* Use the vault's active palette"));
    assert.match(cockpit, /\.amh-view\.amh-cockpit-view[^}]+var\(--background-primary\)/);
    assert.match(cockpit, /\.theme-light \.amh-console\.amh-cockpit[^}]+--amh-sky: color-mix/);
    assert.match(cockpit, /\.theme-light \.amh-console\.amh-cockpit[^}]+--amh-chart-track: color-mix/);
    for (const selector of ["dial-track", "health-track"]) {
        assert.match(cockpit, new RegExp("\\.amh-" + selector + "[^}]+stroke: var\\(--amh-chart-track\\)"));
    }
    assert.doesNotMatch(cockpit, /data-palette|color-scheme:|--(?:text-normal|background-primary|background-secondary):|#[0-9a-f]{6}/i);
});

test("lineage traverses typed multi-hop paths, handles a cycle and opens real notes", async () => {
    const paths = ["sources/source.md", "inbox/needs-review/capture.md", "inbox/proposals/pending.md",
        "wiki/nodes/archive.md", "wiki/nodes/replacement.md", "wiki/nodes/reference.md", "inbox/needs-review/sibling.md"];
    const titles = ["Original source", "Capture excerpt", "Historical proposal", "Archived decision", "Replacement", "Reference",
        "Sibling capture"];
    const layers = ["source", "capture", "proposal", "memory", "memory", "memory", "capture"];
    const meanings = ["拆解切片", "提炼提案", "审批归档", "覆盖演化", "交叉引用"];
    const { state, root } = await openConsole(state => {
        state.lineage = {
            nodes: Object.fromEntries(paths.map((key, i) => [key, {
                layer: layers[i], title: titles[i], summary: "Concrete <b>excerpt</b> " + i,
                path: i === 2 ? null : key, archive_path: i === 2 ? paths[3] : null,
            }])),
            edges: meanings.map((label, i) => ({
                from: paths[i], to: paths[i + 1], kind: i === 2 ? "archive" : "other", label,
            })).concat({ from: paths[5], to: paths[3], kind: "cite", label: "回环引用" },
                { from: paths[0], to: paths[6], kind: "slice", label: "拆解切片" }),
        };
    }, "overview");
    root.click("记忆血缘与演进");
    const lanes = () => root.find(node => node.cls === "amh-lineage-lanes");
    assert.match(lanes().textContent, /Original source.*-3 跳|-3 跳.*Original source/);
    assert.match(lanes().textContent, /已批提案快照.*Concrete <b>excerpt<\/b> 2/);
    assert.ok(lanes().find(node => node.tag === "span" && node.text.includes("提炼提案")));
    assert.equal(lanes().find(node => node.tag === "b"), undefined);
    buttonNamed(root, "1 跳").dispatch("click");
    assert.equal(lanes().find(node => node.tag === "h3" && node.textContent === "Original source"), undefined);
    assert.equal(root.find(node => node.attr["aria-pressed"] === "true" && node.text === "1 跳").tag, "button");
    const focus = root.find(node => node.attr["aria-label"] === "血缘焦点");
    focus.value = paths[1];
    focus.dispatch("change");
    buttonNamed(root, "2 跳").dispatch("click");
    assert.match(lanes().textContent, /关联分支.*2 跳.*Sibling capture/);
    focus.value = paths[0];
    focus.dispatch("change");
    buttonNamed(root, "全链路").dispatch("click");
    assert.match(lanes().textContent, /\+5 跳.*Reference/);
    assert.match(root.textContent, /7 个节点 · 7 条关系/);
    const replacement = lanes().find(node => node.cls === "amh-lineage-card" &&
        node.find(child => child.tag === "h3" && child.textContent === "Replacement"));
    replacement.find(node => node.tag === "h3").click("Replacement");
    assert.deepEqual(state.links.at(-1), [paths[4], "", "split"]);
    const history = lanes().find(node => node.cls === "amh-lineage-card" &&
        node.find(child => child.tag === "h3" && child.textContent.includes("Historical proposal")));
    history.click("打开归档记忆");
    assert.deepEqual(state.links.at(-1), [paths[3], "", "split"]);
});

test("health charts use separate note and feedback totals and drill into age and verification", async () => {
    const { state, root } = await openConsole(state => {
        state.active_memories = [
            { ...privateNote, title: "Verified memory", age_days: 7, verification: "verified" },
            { ...privateNote, id: "inferred", path: "wiki/nodes/inferred.md", title: "Inferred memory", age_days: 8, verification: "inferred" },
            { ...privateNote, id: "needs-check", path: "wiki/nodes/new.md", title: "Unknown age", age_days: null, verification: "unverified" },
            { ...privateNote, id: "team", title: "Team memory", layer: "team", age_days: 7, verification: "verified" },
        ];
        state.metrics.helpful = 6;
        state.metrics.misleading = 2;
    }, "overview");
    root.click("健康与维护");
    const charts = () => root.find(node => node.cls === "amh-health-charts");
    const donut = charts().find(node => node.tag === "svg" && node.attr.role === "img");
    assert.match(donut.attr["aria-label"], /已验证 1.*推断 1.*待核验 1/);
    assert.equal(donut.children.filter(node => node.attr.class === "amh-health-segment").length, 3);
    assert.equal(charts().find(node => node.attr["aria-label"] === "有用 6 · 误导 2").children.length, 2);
    const histogram = charts().find(node => node.cls === "amh-health-columns");
    assert.equal(histogram.children.length, 5);
    assert.match(histogram.children[0].textContent, /1 7 天内/);
    assert.match(histogram.children[4].textContent, /1 日期未知/);
    assert.ok(charts().find(node => node.cls === "amh-segments" && String(node.attr["aria-label"]).includes("个人正式记忆 3")));
    const clearInspection = charts().find(node => node.cls === "amh-bar-row" && node.textContent.includes("巡检无异常"));
    assert.equal(clearInspection.tag, "div");
    histogram.click("8–30 天");
    assert.equal(state.view.activeFilters.age, "month");
    assert.match(root.textContent, /Inferred memory/);
    assert.doesNotMatch(root.textContent, /Verified memory|Unknown age|Team memory/);
    root.click("健康与维护");
    charts().click("已验证 · 1");
    assert.equal(state.view.activeFilters.verification, "verified");
    assert.match(root.textContent, /Verified memory/);
    assert.doesNotMatch(root.textContent, /Unknown age|Team memory/);
});

test("defaults to Chinese across host locales and requires an explicit English override", async () => {
    for (const [hostLanguage, override, title, command, approval] of [
        [undefined, {}, "总览", "健康与维护", "批准提案入库"],
        ["", {}, "总览", "健康与维护", "批准提案入库"],
        ["zh-cn", {}, "总览", "健康与维护", "批准提案入库"],
        ["en", {}, "总览", "健康与维护", "批准提案入库"],
        ["fr", { locale: "en-US" }, "总览", "健康与维护", "批准提案入库"],
        ["zh-cn", { language: "en" }, "Overview", "Open Health & Maintenance", "Approve proposal"],
    ]) {
        const { state, root, workspace } = await openConsole((state, plugin) => {
            state.hostLanguage = hostLanguage;
            Object.assign(plugin, override);
        }, "overview");
        assert.ok(root.find(node => node.tag === "h1").text.includes(title));
        assert.equal(state.commands["open-health-maintenance"].name, command);
        state.inspections[proposal.path] = { ...inspection(proposal), status: "proposed" };
        state.activateNote(proposal.path);
        await state.commands["open-inspector-sidebar"].callback();
        assert.equal(workspace.getLeavesOfType(inspectorType).length, 1);
        assert.equal(state.inspector.getDisplayText(), "笔记记忆透视");
        state.activateNote(proposal.path);
        await state.commands["approve-active-proposal"].callback();
        assert.equal(state.modal.title, approval);
    }
});

for (const [locale, tab, healthHeadings, cues] of [
    [undefined, "健康与维护",
        ["总体运行态势诊断", "上下文自动降噪", "自动召回反馈与实测证据流", "知识保鲜、待审积压与启动安全"],
        ["审查高风险提案 · 1 条", "常规提案", "主题「review:defaults」待裁决", "已限制 Agent 访问", "已自动静默 · 保留按需检索",
            "熔断限制了 Agent 自动回写", "客户端可能截断", "审查高风险提案 · 1 条", "恢复默认注入", "预览历史会话自动归因"]],
    ["en", "Health & Maintenance",
        ["Overall operating diagnosis", "Automatic context filtering", "Automatic recall feedback and verification evidence",
            "Memory freshness, review backlog and startup safety"],
        ["Review high-risk proposals · 1", "regular proposals", "Topic “review:defaults” awaits resolution", "Agent access is restricted",
            "Automatically silenced · Available on demand", "pausing automatic agent reports", "client may truncate it",
            "Review high-risk proposals · 1", "Restore default injection", "Preview attribution for imported sessions"]],
]) {
    test(`renders cockpit telemetry and preserves maintenance actions in ${locale ?? "default Chinese"}`, async () => {
        const { state, root } = await openConsole((state, plugin) => {
            if (locale) plugin.locale = locale;
            state.proposals = [proposal, { ...proposal, id: "strict", tier: "L3" }];
            state.emergency = { mode: "restricted" };
            state.conflicts = [conflict];
            state.counts.flagged = 32;
            state.metrics.total_recalled_entries = 614;
            state.metrics.auto_suppressed_from_pack = [{
                ...privateNote, title: "Filtered fixture", reasons: { low_utility: { codex: 5 } },
            }];
            state.metrics.startup_sizes.files.push({ path: "exports/claude/CLAUDE.md", level: "high" });
        }, "overview");
        assert.match(root.textContent, /COMMAND CONSOLE/);
        assert.ok(root.find(node => node.cls === "amh-kpis"));
        assert.ok(root.find(node => node.tag === "svg"));
        assert.match(root.textContent, new RegExp(cues[0]));
        root.click(tab);
        const health = root.find(node => node.cls === "amh-panel");
        assert.equal(root.find(node => node.cls === "amh-kpis"), undefined);
        const sections = health.children.filter(section => section.tag === "section");
        assert.deepEqual(sections.map(section => section.firstElementChild.text), healthHeadings);
        assert.ok(health.find(node => node.cls === "amh-status-matrix"));
        for (const cue of [cues[3], ...cues.slice(4), "exports/claude/CLAUDE.md"]) assert.ok(root.textContent.includes(cue), cue);
        root.click(cues.at(-3));
        assert.equal(state.view.tab, "review");
    });
}

test("English distinguishes lifecycle corrections from agent evidence and allows manual verdicts only for active matches", async () => {
    const { root } = await openConsole((state, plugin) => {
        plugin.locale = "en";
        state.metrics.recent_auto_feedback = [
            { ...privateNote, title: "Verified note", agent: "codex", verdict: "helpful", signal_source: "agent_verified",
                evidence: "A regression test confirmed the path." },
            { ...privateNote, id: "retired", path: "wiki/nodes/retired.md", title: "Retired note", signal_source: "lifecycle_correction",
                evidence: "recall by transition" },
        ];
    });
    root.click("Health & Maintenance");
    const verified = root.find(node => node.tag === "article" && node.textContent.includes("Verified note"));
    const retired = root.find(node => node.tag === "article" && node.textContent.includes("Retired note"));
    assert.match(verified.textContent, /codex verified.*regression test.*Mark helpful/);
    assert.match(retired.textContent, /system logged it as outdated.*recall by transition/);
    assert.doesNotMatch(retired.textContent, /Mark helpful|Mark misleading/);
});

test("recall debugger simulates with separate CLI arguments and renders explanations as text", async () => {
    const literal = "<script>untrusted()</script>";
    const { state, root } = await openConsole(state => {
        state.pack = {
            content: "# Context Pack\n" + literal, budget_tokens: 1200, estimated_tokens: 350,
            explanations: [{ id: literal, section: "Known Pitfalls", bm25_score: -2.3,
                matched_terms: ["matched"], warnings: ["anchor_missing"] }],
            filtered_items: [{ id: "omitted", section: "Known Pitfalls", reason: "budget_exceeded" }],
            filtered_summary: { redacted_count: 2, anchor_demoted_count: 1, budget_omitted_count: 1 },
        };
    });
    root.click("召回调试台");
    root.click("模拟召回");
    assert.match(root.textContent, /请填写任务/);
    assert.equal(state.calls.length, 1);
    const fill = (label, value, event = "input") => {
        const field = root.find(el => el.tag === "label" && el.text === label).firstElementChild;
        field.value = value;
        field.dispatch(event);
    };
    fill("任务", "--literal task $(false)");
    fill("Agent", "chatgpt", "change");
    fill("项目（可选）", "test");
    fill("工作目录（可选）", "/folder with spaces");
    fill("Token 预算", "1200");
    root.click("模拟召回");
    await turn();
    assert.deepEqual(state.calls[1].args.slice(1), [
        "obsidian", "simulate-pack", "--agent", "chatgpt", "--task=--literal task $(false)",
        "--budget", "1200", "--project=test", "--cwd=/folder with spaces", "--json",
    ]);
    assert.ok(root.find(node => node.attr["aria-label"] === "预算单位（估算） 350 / 1200"));
    assert.match(root.textContent, /预算单位（估算） 350 \/ 1200/);
    const copied = [];
    state.view.root.ownerDocument.defaultView = { navigator: { clipboard: { writeText: text => copied.push(text) } } };
    root.click("复制上下文包");
    await turn();
    assert.deepEqual(copied, [state.pack.content]);
    assert.equal(state.notices.at(-1), "已复制");
    assert.equal(root.find(node => node.tag === "pre").text, state.pack.content);
    assert.match(root.textContent, /Known Pitfalls · BM25 -2.3.*匹配词 matched.*anchor_missing/);
    assert.match(root.textContent, /引用脱敏 2.*锚点降权 1.*超出预算 1/);
    assert.match(root.textContent, /omitted · Known Pitfalls · budget_exceeded/);
    assert.equal(root.find(node => node.tag === "script"), undefined);
});

test("active memories show an overlay chip and a read-only team badge", async () => {
    const { root } = await openConsole(state => {
        state.overlay = { attached: true, team_memory_count: 1, team_firewall_blocked: 2 };
        state.active_memories = [{ ...privateNote, layer: "personal" }, {
            id: "team-note", path: privateNote.path, title: "<b>团队记忆</b>",
            type: "decision", sensitivity: "project-public", layer: "team",
        }];
    });
    assert.match(root.find(el => el.cls === "amh-console-status").textContent, /团队可见 1 · 拦截 2/);
    root.click("正式记忆巡检");
    const teamRow = root.find(el => el.cls === "amh-row amh-team-row");
    assert.match(teamRow.textContent, /<b>团队记忆<\/b>.*team · 只读/);
    assert.equal(teamRow.find(el => el.tag === "b"), undefined);
    assert.equal(teamRow.find(el => el.tag === "button"), undefined);
    const teamCard = root.find(el => el.children.includes(teamRow));
    assert.equal(teamCard.find(el => el.tag === "button"), undefined);
    assert.equal(root.find(el => el.cls === "amh-badge" && el.text === "personal").text, "personal");
});

test("recall debugger compares baseline and capped delegation results in one run", async () => {
    const { state, root } = await openConsole(state => {
        state.pack = { content: "Agent results", budget_tokens: 6000, estimated_tokens: 300,
            explanations: [], filtered_items: [], filtered_summary: {} };
        state.delegatedPack = { ...state.pack, content: "Worker results", estimated_tokens: 200 };
    });
    root.click("召回调试台");
    const task = root.find(el => el.tag === "textarea");
    task.value = "Review the release";
    task.dispatch("input");
    const choice = root.find(el => el.tag === "label" && el.text === "委托降权模拟").firstElementChild;
    assert.deepEqual(choice.children.map(option => [option.value, option.text]), [
        ["", "无"], ["public", "委托卡: public"], ["project-public", "委托卡: project-public"],
    ]);
    choice.value = "project-public";
    choice.dispatch("change");
    root.click("模拟召回");
    await turn();
    assert.equal(state.calls.length, 3);
    assert.deepEqual(state.calls[2].args.slice(-3), ["--delegation-sensitivity", "project-public", "--json"]);
    assert.deepEqual(state.calls[1].args.slice(0, -1), state.calls[2].args.slice(0, -3));
    const comparison = root.find(el => el.cls === "amh-comparison");
    assert.match(comparison.children[0].textContent, /Agent 权限.*Agent results/);
    assert.match(comparison.children[1].textContent, /委托卡: project-public.*Worker results/);
});

test("each conflict action requires confirmation and creates a proposal through conflicts resolve", async () => {
    const { state, root } = await openConsole(state => { state.conflicts = [conflict]; });
    root.click("冲突裁决台");
    assert.equal(root.find(node => node.tag === "pre" && node.text === leftPeer.body_preview).tag, "pre");
    assert.equal(root.find(node => node.tag === "img"), undefined);
    root.click("保留左侧");
    state.modal.contentEl.click("取消");
    assert.equal(state.calls.length, 1);

    for (const [button, id] of [["保留左侧", "left"], ["保留右侧", "right"]]) {
        const count = state.calls.length;
        root.click(button);
        assert.equal(state.calls.length, count);
        state.modal.contentEl.click("生成待审提案");
        await turn();
        assert.deepEqual(state.calls[count].args.slice(1), [
            "conflicts", "resolve", "review:defaults", "--keep", id, "--project=test", "--scope=project", "--json",
        ]);
        assert.match(root.textContent, /待审批的冲突裁决/);
        assert.ok(state.notices.includes("已生成待审提案 resolution"));
        root.click("冲突裁决台");
    }
    const count = state.calls.length;
    root.click("合并两条");
    const dialog = state.modal.contentEl;
    dialog.click("生成待审提案");
    assert.equal(state.calls.length, count);
    assert.ok(dialog.find(node => node.tag === "input").invalid);
    dialog.find(node => node.tag === "input").value = "--literal title";
    dialog.find(node => node.tag === "textarea").value = "合并正文\n$(false)";
    dialog.click("生成待审提案");
    await turn();
    assert.deepEqual(state.calls[count].args.slice(1), [
        "conflicts", "resolve", "review:defaults", "--merge-title=--literal title", "--merge-body=合并正文\n$(false)",
        "--project=test", "--scope=project", "--json",
    ]);
    assert.ok(state.calls.every(call => call.args[1] !== "proposals"));
});

function inspection(note = privateNote) {
    return {
        ...note, found: true, status: "active", topic_key: "review:defaults",
        agent_visibility: [
            { agent: "codex", role: "Coding", access: "reference" },
            { agent: "chatgpt", role: "Conversation", access: "deny" },
            { agent: "local", role: "Local", access: "allow" },
        ],
        recall_count: 4, last_recalled_at: "2026-01-02T01:00:00Z", feedback: { helpful: 2, misleading: 1 },
        anchor_missing: ["src/missing.js"], anchor_invalid: ["../invalid.js"], conflict_with: [rightPeer],
        lineage: { supersedes: [leftPeer], superseded_by: [rightPeer], source_path: "sources/sample.md" },
    };
}

test("sidebar refreshes on active note and same-leaf file changes, ignoring late results", async () => {
    const { state, workspace } = await openConsole();
    const missing = "wiki/nodes/missing.md";
    const deferred = new Map();
    state.inspections[privateNote.path] = inspection();
    state.deferInspection = (path, reply) => deferred.set(path, reply);
    state.activateNote(privateNote.path);
    await state.commands["open-inspector-sidebar"].callback();
    assert.equal(state.inspector.getDisplayText(), "笔记记忆透视");
    assert.equal(workspace.getLeavesOfType(inspectorType)[0].where, "right");
    assert.deepEqual(state.calls[1].args.slice(1), ["obsidian", "inspect", privateNote.path, "--json"]);
    state.activateNote(missing);
    deferred.get(missing)();
    await turn();
    const sidebar = state.inspector.contentEl;
    assert.match(sidebar.textContent, /没有记忆索引记录/);
    deferred.get(privateNote.path)();
    await turn();
    assert.doesNotMatch(sidebar.textContent, /私有记忆/);
    state.deferInspection = null;
    state.events["file-open"]({ path: privateNote.path });
    await turn();
    assert.match(sidebar.textContent, /codex.*reference.*chatgpt.*deny.*local.*allow/);
    assert.match(sidebar.textContent, /召回 4 次 · 最近 2026-01-02T01:00:00Z.*有用 2 · 误导 1/);
    assert.match(sidebar.textContent, /src\/missing.js.*\.\.\/invalid.js/);
    assert.match(sidebar.textContent, /review:defaults.*主题冲突.*右侧条目/);
    sidebar.click("替代了 · 左侧条目");
    assert.deepEqual(state.links.at(-1), [leftPeer.path, "", "tab"]);
    sidebar.click("被替代为 · 右侧条目");
    assert.deepEqual(state.links.at(-1), [rightPeer.path, "", "tab"]);
    sidebar.click("证据 · sources/sample.md");
    assert.deepEqual(state.links.at(-1), ["sources/sample.md", "", "tab"]);
    const count = state.calls.length;
    state.activateNote("obsidian/Lineage.canvas");
    assert.equal(state.calls.length, count);
    assert.match(sidebar.textContent, /打开一份 Markdown 笔记/);
});

test("status bar opens the console and palette actions respect the approval confirmation gate", async () => {
    const { state, root, workspace } = await openConsole();
    state.inspections[proposal.path] = { ...inspection(proposal), status: "proposed" };
    state.active_memories = [inspection()];
    state.inspections[privateNote.path] = state.active_memories[0];
    assert.equal(state.status.textContent, "🛡️ AMH · 有提案等待审批");
    state.status.click("AMH");
    await turn();
    assert.equal(workspace.getLeavesOfType(viewType)[0], state.activeLeaf);
    state.conflicts = [conflict];
    state.emergency = { mode: "restricted" };
    root.click("刷新数据");
    await turn();
    assert.equal(state.status.textContent, "🛡️ AMH · 有提案等待审批");

    const approve = state.commands["approve-active-proposal"].callback;
    const flag = state.commands["flag-active-memory-misleading"].callback;
    state.activateNote(proposal.path);
    const before = state.calls.length;
    await approve();
    assert.equal(state.modal.title, "批准提案入库");
    assert.deepEqual(state.calls.slice(before).map(call => call.args.slice(1)), [
        ["obsidian", "inspect", proposal.path, "--json"],
    ]);
    state.modal.contentEl.click("取消");
    await approve();
    state.modal.contentEl.click("确认批准");
    await turn();
    assert.deepEqual(state.calls.at(-2).args.slice(1), [
        "proposals", "approve", proposal.proposal_key, "--by", "obsidian_ui", "--exact",
    ]);
    assert.equal(state.status.textContent, "🛡️ AMH · 采集收件箱待分拣");

    state.activateNote(privateNote.path);
    const feedbackStart = state.calls.length;
    await flag();
    assert.deepEqual(state.calls.slice(feedbackStart).map(call => call.args.slice(1)), [
        ["obsidian", "inspect", privateNote.path, "--json"],
        ["hygiene", "feedback", privateNote.id, "--signal", "misleading", "--json"],
        ["obsidian", "data"],
    ]);
    assert.equal(state.modal, null);
    assert.equal(state.active_memories[0].feedback.misleading, 2);
});

test("timeline filters projects and opens both lineage views", async () => {
    const { state, root, workspace } = await openConsole(state => {
        state.timeline = [
            { ...leftPeer, project: "test", kind: "feedback", timestamp: "2026-01-02", detail: "helpful" },
            { ...rightPeer, project: "other", kind: "created", timestamp: "2026-01-01", detail: "" },
        ];
    });
    root.click("演化时间线");
    assert.match(root.textContent, /反馈.*左侧条目.*创建.*右侧条目/);
    const select = root.find(node => node.attr["aria-label"] === "时间线项目");
    select.value = "other";
    select.dispatch("change");
    assert.doesNotMatch(root.textContent, /左侧条目/);
    root.click("右侧条目");
    assert.deepEqual(state.links.at(-1), [rightPeer.path, "", "split"]);
    root.click("打开血缘画布");
    assert.deepEqual(state.links.at(-1), ["obsidian/Lineage.canvas", "", "split"]);
    root.click("打开全景关系图谱");
    await turn();
    assert.equal(workspace.getLeavesOfType("graph").length, 1);
});

function studioReview(item, options = {}) {
    return {
        found: true, editable: true, kind: "proposal", id: item.id, path: item.path,
        revision: "revision-1", target_path: item.approval_target, chat_history: [],
        draft: {
            title: item.title, type: item.type, scope: "project", project: item.project,
            sensitivity: item.sensitivity, topic_key: "reviews/example", applies_when: "",
            valid_from: "2026-01-01", valid_until: "", body: "Prelude\nOriginal\nClosing",
        },
        ...options,
    };
}

function control(root, label) {
    const field = root.find(node => node.attr["aria-label"] === label);
    assert.ok(field, label);
    return field;
}

function edit(root, label, value) {
    const field = control(root, label);
    field.value = value;
    field.dispatch(field.tag === "select" ? "change" : "input");
}

function buttonNamed(root, label) {
    const element = root.find(node => node.tag === "button" && node.text === label);
    assert.ok(element, label);
    return element;
}

const detailPane = root => root.find(node => node.cls === "amh-detail-pane");
const commands = state => state.calls.map(call => call.args.slice(1));

test("selects only one review detail, switches it by keyboard, and removes it when filtered out", async () => {
    const second = { ...proposal, id: "second", title: "Second item", path: "inbox/proposals/second.md", scope: "project" };
    const { state, root } = await openConsole(state => state.proposals = [proposal, second]);
    const split = root.find(node => node.cls === "amh-split-layout");
    const row = split.find(node => node.attr.role === "button" && node.textContent.includes(second.title));
    assert.equal(row.attr["aria-pressed"], "false");
    assert.match(detailPane(root).textContent, /评审标题/);
    let prevented = false;
    row.dispatch("keydown", { key: "Enter", preventDefault: () => { prevented = true; } });
    assert.ok(prevented);
    assert.equal(row.attr["aria-pressed"], "true");
    assert.match(row.cls, /is-selected/);
    assert.match(detailPane(root).textContent, /Second item/);
    root.click("查看原文件");
    assert.equal(state.links.at(-1)[0], second.path);
    edit(root, "搜索记忆", "absent");
    assert.equal(detailPane(root), undefined);
    edit(root, "搜索记忆", "评审标题");
    assert.match(detailPane(root).textContent, /评审标题/);
    assert.deepEqual(commands(state), [["obsidian", "data"]]);
});

test("narrow review returns to the same selected row and restores both scroll positions", async () => {
    const other = { ...proposal, id: "other-proposal", title: "另一条提案" };
    const { root } = await openConsole(state => { state.proposals = [proposal, other]; });
    const split = root.find(node => node.cls === "amh-split-layout");
    const list = split.find(node => node.cls === "amh-master-list");
    const row = list.children[1];
    assert.equal(split.dataset.view, "list");
    assert.equal(root.find(node => node.text === "← 返回列表").tag, "button");

    root.scrollTop = 124;
    list.scrollTop = 356;
    row.dispatch("keydown", { key: "Enter", preventDefault() {} });
    assert.equal(split.dataset.view, "detail");
    assert.equal(root.scrollTop, 0);
    assert.equal(row.attr["aria-pressed"], "true");
    assert.ok(detailPane(root).find(node => node.tag === "h3" && node.text === other.title).focused);

    list.scrollTop = 0;
    root.click("返回列表");
    assert.equal(split.dataset.view, "list");
    assert.equal(root.scrollTop, 124);
    assert.equal(list.scrollTop, 356);
    assert.equal(row.attr["aria-pressed"], "true");
    assert.ok(row.focused);
});

test("proposal and capture filters are independent and clearing an empty result only affects its queue", async () => {
    const second = { ...proposal, id: "other-proposal", project: "other", title: "另一条提案", tier: "L3" };
    const secondCapture = { ...capture, id: "other-capture", project: "archive", title: "另一条采集" };
    const { root } = await openConsole(state => {
        state.proposals = [proposal, second];
        state.captures = [capture, secondCapture];
    });
    const count = () => root.find(node => node.cls === "amh-queue-count").text;
    const proposalQueue = () => root.click("待审批提案 (2)");
    const captureQueue = () => root.click("外部采集 Captures (2)");
    const query = () => control(root, "搜索记忆");
    const project = () => control(root, "按项目筛选");

    root.click("L3 · 高风险 (1)");
    edit(root, "搜索记忆", second.title);
    edit(root, "按项目筛选", second.project);
    root.click("project-public");
    assert.equal(count(), "显示 1 / 2 条");
    captureQueue();
    assert.equal(query().value, "");
    assert.equal(project().value, "");
    assert.equal(count(), "显示 2 / 2 条");
    edit(root, "搜索记忆", "没有这条采集");
    edit(root, "按项目筛选", secondCapture.project);
    buttonNamed(root, "public").dispatch("click");
    assert.equal(count(), "显示 0 / 2 条");
    assert.match(root.textContent, /当前筛选没有匹配项/);

    proposalQueue();
    assert.equal(query().value, second.title);
    assert.equal(project().value, second.project);
    assert.equal(buttonNamed(root, "project-public").attr["aria-pressed"], "true");
    assert.equal(buttonNamed(root, "L3 · 高风险 (1)").attr["aria-pressed"], "true");
    captureQueue();
    assert.equal(query().value, "没有这条采集");
    assert.equal(project().value, secondCapture.project);
    assert.equal(buttonNamed(root, "public").attr["aria-pressed"], "true");
    root.click("清除筛选");
    assert.equal(count(), "显示 2 / 2 条");
    assert.equal(query().value, "");
    assert.equal(project().value, "");
    assert.ok(query().focused);
    assert.equal(root.find(node => node.text === "清除筛选"), undefined);
    proposalQueue();
    assert.equal(query().value, second.title);
    assert.equal(count(), "显示 1 / 2 条");
});

test("an empty queue explains that there are no pending items", async () => {
    const { root } = await openConsole(state => { state.proposals = []; });
    assert.match(root.textContent, /暂无待审批提案/);
    assert.match(root.textContent, /显示 0 \/ 0 条/);
    assert.equal(root.find(node => node.text === "清除筛选"), undefined);
});

test("refines across turns, previews and undoes AI changes, then saves and approves the exact new revision", async () => {
    const review = studioReview(proposal);
    let saved = review;
    let round = 0;
    const { state, root } = await openConsole(state => {
        state.studioCommand = (command, reply, fail, input) => {
            if (command[1] === "review-item") reply(saved);
            else if (command[1] === "refine") {
                round++;
                const expected = round === 1 ? [] : [
                    { role: "user", content: "精炼为规则要点" }, { role: "assistant", content: "第一轮" },
                ];
                assert.deepEqual(input.history, expected);
                assert.equal(input.draft.applies_when, "Manual boundary");
                assert.equal(input.draft.valid_from, "2026-01-01");
                assert.equal(input.draft.body, round === 1 ? review.draft.body : "Prelude\nFirst AI edit\nClosing");
                reply({
                    revision: saved.revision, assistant_reply: round === 1 ? "第一轮" : "第二轮",
                    backend_used: "rule-assist", changed_fields: ["body"],
                    draft: { ...input.draft, body: `Prelude\n${round === 1 ? "First AI edit" : "Second AI edit"}\nClosing` },
                });
            } else if (command[1] === "update") {
                assert.equal(command[4], saved.revision);
                const revision = saved.revision === "revision-1" ? "revision-2" : "revision-3";
                const target_path = revision === "revision-3" ? "wiki/pitfalls/proposal.md" : review.target_path;
                saved = { ...review, revision, target_path, draft: input.draft };
                reply(saved);
            } else if (command[1] === "approve") {
                assert.equal(saved.draft.body, "Exact final Markdown");
                assert.equal(saved.draft.type, "pitfall");
                state.proposals = [];
                reply({ ok: true });
            } else return false;
            return true;
        };
    });
    root.click("✨ 对话改写 / 编辑定稿");
    await turn();
    edit(root, "适用条件", "Manual boundary");
    root.click("精炼为规则要点");
    assert.equal(control(root, "AI 改写指令").value, "精炼为规则要点");
    root.click("发送给 AI 改写");
    await turn();
    assert.match(root.textContent, /rule-assist/);
    assert.match(root.textContent, /已修改（未保存）/);
    edit(root, "AI 改写指令", "继续改写");
    control(root, "AI 改写指令").dispatch("keydown", { key: "Enter", ctrlKey: true, preventDefault() {} });
    await turn();
    assert.ok(root.find(node => node.dataset.diff === "del" && node.text === "- Original"));
    assert.ok(root.find(node => node.dataset.diff === "add" && node.text === "+ Second AI edit"));
    assert.ok(root.find(node => node.dataset.diff === "ctx" && node.text === "  Closing"));
    const secondTurn = root.find(node => node.dataset.role === "assistant" && node.textContent.includes("第二轮"));
    secondTurn.click("撤回此轮改写");
    assert.equal(control(root, "正文 Markdown").value, "Prelude\nFirst AI edit\nClosing");
    assert.doesNotMatch(root.textContent, /第二轮/);
    root.click("保存待审稿");
    await turn();
    assert.ok(state.notices.includes("已保存提案修改"));
    assert.match(root.textContent, /无未保存修改/);
    edit(root, "正文 Markdown", "Exact final Markdown");
    edit(root, "类型", "pitfall");
    edit(root, "标题", "Final title");
    root.click("保存并批准入库");
    assert.match(state.modal.contentEl.textContent, /Final title.*wiki\/pitfalls\/proposal.md/);
    assert.equal(state.calls.length, 6);
    state.modal.contentEl.click("确认批准");
    await turn();
    assert.deepEqual(commands(state), [
        ["obsidian", "data"],
        ["obsidian", "review-item", proposal.path, "--json"],
        ["proposals", "refine", proposal.id, "--input", "-", "--json"],
        ["proposals", "refine", proposal.id, "--input", "-", "--json"],
        ["proposals", "update", proposal.id, "--if-revision", "revision-1", "--input", "-", "--json"],
        ["obsidian", "data"],
        ["proposals", "update", proposal.id, "--if-revision", "revision-2", "--input", "-", "--json"],
        ["proposals", "approve", proposal.id, "--by", "obsidian_ui", "--exact", "--if-revision", "revision-3"],
        ["obsidian", "data"],
    ]);
    assert.ok(state.notices.includes("已按改写定稿批准入库"));
    assert.equal(detailPane(root), undefined);
});

for (const [kind, item, action, label] of [
    ["capture", capture, "promote-capture", "定稿并生成待审提案"],
    ["canonical", privateNote, "supersede", "生成替代提案"],
]) {
    test(`opens the ${kind} Studio and selects the new pending proposal after ${action}`, async () => {
        const newItem = { ...proposal, id: "new-proposal", title: "New pending proposal" };
        const review = studioReview(item, { kind });
        const { state, root } = await openConsole(state => {
            state.studioCommand = (command, reply, fail, input) => {
                if (command[1] === "review-item") reply(review);
                else if (command[1] === "refine") {
                    reply({ revision: review.revision, draft: { ...input.draft, body: "AI finalized Markdown" },
                        assistant_reply: "已定稿", backend_used: "rule-assist", changed_fields: ["body"] });
                } else if (command[1] === action) {
                    assert.deepEqual(input.draft, { ...review.draft, body: "AI finalized Markdown" });
                    state.proposals = [proposal, newItem];
                    reply({ ok: true, proposal_id: newItem.id });
                } else return false;
                return true;
            };
        });
        if (kind === "capture") {
            root.click("外部采集 Captures");
            root.click("编辑并生成待审提案");
        } else {
            root.click("正式记忆巡检");
            root.click("对话改写提案");
        }
        await turn();
        edit(root, "AI 改写指令", "Rewrite it");
        root.click("发送给 AI 改写");
        await turn();
        root.click(label);
        await turn();
        assert.deepEqual(commands(state).slice(1), [
            ["obsidian", "review-item", item.path, "--json"],
            ["proposals", "refine", item.id, "--input", "-", "--json"],
            ["proposals", action, item.id, "--if-revision", "revision-1", "--input", "-", "--json"],
            ["obsidian", "data"],
        ]);
        assert.ok(state.notices.includes(`已${kind === "capture" ? "生成待审提案" : "生成替代提案"} ${newItem.id}`));
        assert.match(detailPane(root).textContent, /New pending proposal/);
        assert.equal(root.find(node => node.cls.includes("is-selected")).attr["aria-pressed"], "true");
    });
}

test("protects local edits on a revision conflict, reloads for comparison, and retries against the new revision", async () => {
    let review = studioReview(proposal);
    const { state, root } = await openConsole(state => {
        state.studioCommand = (command, reply, fail, input) => {
            if (command[1] === "review-item") reply(review);
            else if (command[1] === "update") {
                if (command[4] === "revision-1") fail("REVISION_CONFLICT: changed externally");
                else reply({ ...review, revision: "revision-3", draft: input.draft });
            } else return false;
            return true;
        };
    });
    root.click("编辑定稿");
    await turn();
    edit(root, "正文 Markdown", "My unsaved Markdown");
    root.click("保存并批准入库");
    state.modal.contentEl.click("确认批准");
    await turn();
    assert.match(root.find(node => node.attr.role === "alert").textContent, /草稿已保留/);
    assert.equal(control(root, "正文 Markdown").value, "My unsaved Markdown");
    assert.equal(commands(state).some(command => command[1] === "approve"), false);
    assert.ok(buttonNamed(root, "💾 保存待审稿").disabled);
    review = { ...review, revision: "revision-2", draft: { ...review.draft, body: "Externally changed" } };
    root.click("重新加载最新文件");
    await turn();
    assert.equal(control(root, "正文 Markdown").value, "My unsaved Markdown");
    assert.ok(root.find(node => node.dataset.diff === "del" && node.text === "- Externally changed"));
    root.click("保存待审稿");
    await turn();
    assert.deepEqual(commands(state).slice(-2), [
        ["proposals", "update", proposal.id, "--if-revision", "revision-2", "--input", "-", "--json"],
        ["obsidian", "data"],
    ]);
});

test("renders chat and diff payloads as literal text, passes input only over stdin, and clears persisted chat", async () => {
    const payload = '<img src=x onerror="evil()"> $(false)';
    const review = studioReview(proposal, { chat_history: [{ role: "assistant", content: "<script>previous()</script>" }] });
    const { state, root } = await openConsole(state => {
        state.studioCommand = (command, reply, fail, input) => {
            if (command[1] === "review-item") reply(review);
            else if (command.includes("--reset-history")) reply({ ok: true, chat_history: [] });
            else if (command[1] === "refine") {
                assert.equal(input.instruction, payload);
                assert.equal(input.history[0].content, review.chat_history[0].content);
                reply({ revision: review.revision, assistant_reply: payload, backend_used: "rule-assist",
                    changed_fields: ["body"], draft: { ...review.draft, body: payload } });
            } else return false;
            return true;
        };
    });
    root.click("编辑定稿");
    await turn();
    assert.match(root.textContent, /<script>previous\(\)<\/script>/);
    edit(root, "AI 改写指令", payload);
    root.click("发送给 AI 改写");
    await turn();
    assert.ok(root.find(node => node.tag === "p" && node.text === payload));
    assert.ok(root.find(node => node.dataset.diff === "add" && node.text === "+ " + payload));
    assert.equal(root.find(node => ["img", "script"].includes(node.tag)), undefined);
    assert.ok(state.calls.every(call => call.options.shell === undefined && !call.args.includes(payload)));
    assert.equal(JSON.parse(state.calls.at(-1).stdin).instruction, payload);
    root.click("清空对话");
    await turn();
    assert.deepEqual(commands(state).at(-1), ["proposals", "refine", proposal.id, "--reset-history", "--json"]);
    assert.equal(root.find(node => node.cls === "amh-chat-thread").children.length, 0);
    root.click("还原初始稿");
    assert.equal(control(root, "正文 Markdown").value, review.draft.body);
});

test("keeps stale Studio responses out of the selected item and displays a read-only draft", async () => {
    const second = { ...proposal, id: "second", title: "Readonly item", path: "inbox/proposals/second.md" };
    const deferred = {};
    const { root } = await openConsole(state => {
        state.proposals = [proposal, second];
        state.studioCommand = (command, reply) => {
            if (command[1] !== "review-item") return false;
            deferred[command[2]] = reply;
            return true;
        };
    });
    root.click("编辑定稿");
    root.find(node => node.attr.role === "button" && node.textContent.includes(second.title)).dispatch("click");
    root.click("编辑定稿");
    deferred[second.path](studioReview(second, { editable: false, readonly_reason: "Governance rule" }));
    await turn();
    deferred[proposal.path](studioReview(proposal));
    await turn();
    assert.match(detailPane(root).textContent, /Governance rule/);
    assert.equal(control(root, "标题").value, second.title);
    assert.equal(control(root, "正文 Markdown").readOnly, true);
    assert.equal(root.find(node => node.text === "✨ 发送给 AI 改写"), undefined);
});

test("opens the Studio for the current indexed wiki note from the Inspector", async () => {
    const { state, root, workspace } = await openConsole(state => {
        state.inspections[privateNote.path] = {
            ...privateNote, found: true, status: "active", agent_visibility: [], feedback: { helpful: 0, misleading: 0 },
            anchor_missing: [], anchor_invalid: [], lineage: { supersedes: [], superseded_by: [] },
        };
        state.studioCommand = (command, reply) => {
            if (command[1] !== "review-item") return false;
            reply(studioReview(privateNote, { kind: "canonical" }));
            return true;
        };
    });
    await state.activateNote(privateNote.path);
    await state.commands["open-inspector-sidebar"].callback();
    await turn();
    state.inspector.contentEl.click("在工作台中对话改写");
    await turn();
    assert.equal(workspace.getLeavesOfType(viewType).length, 1);
    assert.equal(control(root, "标题").value, privateNote.title);
    assert.deepEqual(commands(state).at(-1), ["obsidian", "review-item", privateNote.path, "--json"]);
    assert.ok(buttonNamed(root, "📝 生成替代提案"));
});
