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
        this.style = {};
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

    createDiv(options) { return this.createEl("div", options); }
    addClass() {}
    setText(text) { this.text = text; this.empty(); }
    focus() { this.focused = true; }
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
    sensitivity: "local-private", type: "knowledge_node", stale_warning: { days_since: 100, threshold_days: 90 },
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
        calls: [], notices: [], links: [], views: {}, commands: {}, events: {}, inspections: {},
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
        lineage: { supersessions: [], evidence: [{
            node_path: capture.path, node_title: capture.title, source_path: capture.source_path, source_title: "原始证据",
        }] },
        generated_at: "2026-01-01T00:00:00Z", vault_status: { views_synced: true },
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
    runInNewContext(source, {
        module, process,
        require: name => {
            const modules = {
                obsidian: { Plugin, ItemView, MarkdownView, Modal, Notice },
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
                        const item = state.active_memories.find(entry => entry.id === args[3]);
                        item.feedback[args[5]]++;
                        const demoted = item.feedback.misleading >= 2;
                        reply({ ok: true, id: item.id, ...item.feedback, demoted });
                        return;
                    }
                    if (args[1] === "proposals") {
                        state.proposals = args[2] === "approve-batch"
                            ? state.proposals.filter(item => item.tier !== "L1") : [];
                        state.counts.proposals = state.proposals.length;
                    }
                    const { counts, agents, exposure_by_agent, active_memories, proposals, captures,
                        lineage, generated_at, vault_status, emergency, conflicts, timeline } = state;
                    const action_summary = {
                        pending_by_tier: Object.fromEntries(["L1", "L2", "L3"].map(
                            tier => [tier, proposals.filter(item => item.tier === tier).length])),
                        conflicts_count: conflicts.length, flagged_count: counts.flagged,
                        emergency_mode: emergency?.mode || "normal",
                    };
                    reply({
                        counts, agents, exposure_by_agent, active_memories, proposals, captures,
                        lineage, generated_at, vault_status, emergency, action_summary, conflicts, timeline,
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

async function openConsole(setup = () => {}) {
    const { state, plugin, workspace } = fixture();
    setup(state);
    await plugin.onload();
    state.ready();
    await turn();
    return { state, root: state.view.contentEl, workspace };
}

test("loads a native console, opens notes in splits and renders vault markup as text", async () => {
    const { state, root, workspace } = await openConsole();
    assert.match(root.textContent, /可视化治理中心/);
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
    root.click("打开 6 色");
    await turn();
    assert.equal(workspace.getLeavesOfType("graph").length, 1);
});

test("filters proposals, switches Agent access, and follows evidence links", async () => {
    const { state, root } = await openConsole();
    const search = root.find(node => node.attr.type === "search");
    search.value = "no matching content";
    search.dispatch("input");
    assert.doesNotMatch(root.textContent, /评审标题/);
    search.value = "评审标题";
    search.dispatch("input");
    assert.match(root.textContent, /评审标题/);
    root.click("local-private");
    assert.doesNotMatch(root.textContent, /评审标题/);
    root.click("全部");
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
    const id = "review example$(false)";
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

test("renders emergency banners above the console header and labels proposal tiers", async () => {
    const { state, root } = await openConsole(state => {
        state.emergency = { mode: "restricted", reason: "<b>local incident</b>" };
        state.proposals.push({ ...proposal, id: "strict", tier: "L3" });
    });
    const alert = () => root.find(node => node.cls === "amh-emergency");
    assert.equal(root.firstElementChild.firstElementChild, alert());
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

test("batch approval shows L1 IDs and calls the CLI only after explicit confirmation", async () => {
    const { state, root } = await openConsole(state => {
        state.proposals.push({ ...proposal, id: "first-l1", tier: "L1" },
            { ...proposal, id: "second-l1", tier: "L1" });
    });
    assert.equal(root.find(node => node.cls === "amh-badge" && node.text === "L1").dataset.tone, "allow");
    root.click("⚡ 批量批准 L1");
    assert.match(state.modal.contentEl.textContent, /2 条 L1.*first-l1.*second-l1/);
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

test("action cards show clear states and send review, conflicts and hygiene to their tabs", async () => {
    const { state, root } = await openConsole(state => {
        state.proposals = [];
        state.counts.flagged = 0;
    });
    const card = label => root.find(node => node.cls === "amh-kpi" && node.textContent.includes(label));
    for (const label of ["待审批", "冲突待裁决", "异常巡检", "熔断状态"]) {
        assert.match(card(label).textContent, /✓ 无需处理/);
        assert.equal(card(label).dataset.tone, "allow");
    }
    assert.match(card("熔断状态").textContent, /\(normal\)/);
    assert.ok(root.find(node => node.cls === "amh-level-bar" && node.attr["aria-label"].includes("local-private 1")));
    state.proposals = [proposal];
    state.conflicts = [conflict];
    state.counts.flagged = 1;
    state.emergency = { mode: "restricted" };
    root.click("刷新数据");
    await turn();
    assert.match(card("待审批").textContent, /L1 0 \/ L2 1 \/ L3 0/);
    assert.match(card("冲突待裁决").textContent, /1/);
    assert.match(card("异常巡检").textContent, /1/);
    assert.equal(card("熔断状态").dataset.tone, "deny");
    assert.match(card("熔断状态").textContent, /restricted/);
    card("冲突待裁决").dispatch("click");
    assert.match(root.textContent, /左侧摘要/);
    card("异常巡检").dispatch("click");
    assert.equal(root.find(node => node.text === "⚠️ 仅看异常").attr["aria-pressed"], "true");
    card("待审批").dispatch("click");
    assert.match(root.textContent, /评审标题/);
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
    assert.equal(root.find(node => node.tag === "progress").attr.value, "350");
    assert.equal(root.find(node => node.tag === "pre").text, state.pack.content);
    assert.match(root.textContent, /Known Pitfalls · BM25 -2.3.*匹配词 matched.*anchor_missing/);
    assert.match(root.textContent, /引用脱敏 2.*锚点降权 1.*超出预算 1/);
    assert.match(root.textContent, /omitted · Known Pitfalls · budget_exceeded/);
    assert.equal(root.find(node => node.tag === "script"), undefined);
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
    assert.equal(state.status.textContent, "🛡️ AMH: normal · 待审 1 · 冲突 0");
    state.status.click("AMH");
    await turn();
    assert.equal(workspace.getLeavesOfType(viewType)[0], state.activeLeaf);
    state.conflicts = [conflict];
    state.emergency = { mode: "restricted" };
    root.click("刷新数据");
    await turn();
    assert.equal(state.status.textContent, "🛡️ AMH: restricted · 待审 1 · 冲突 1");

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
    assert.equal(state.status.textContent, "🛡️ AMH: restricted · 待审 0 · 冲突 1");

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
            root.click("对话改写并入库");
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
