const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const viewType = "agent-memory-hub-console";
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
    }

    createEl(tag, options) {
        const child = new Element(tag, options);
        this.children.push(child);
        return child;
    }

    createDiv(options) { return this.createEl("div", options); }
    addClass() {}
    focus() { this.focused = true; }
    setCustomValidity(message) { this.invalid = message; }
    reportValidity() {}
    empty() { this.children.length = 0; }
    setAttribute(key, value) { this.attr[key] = value; }
    addEventListener(event, callback) { this.listeners[event] = callback; }
    dispatch(event) { if (!this.disabled) this.listeners[event](); }
    get firstElementChild() { return this.children[0]; }
    get textContent() { return this.text + this.children.map(child => child.textContent).join(" "); }
    set innerHTML(_) { assert.fail("Vault content must be rendered as text"); }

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
        calls: [], notices: [], links: [],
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
        registerView(type, build) { assert.equal(type, viewType); state.build = build; }
        addRibbonIcon(icon, title, open) { state.ribbon = open; }
        addCommand(command) { state.command = command; }
        registerObsidianProtocolHandler(action, handler) {
            assert.equal(action, "agent-memory-hub");
            state.protocol = handler;
        }
    }
    class ItemView {
        constructor(leaf) { this.leaf = leaf; this.app = app; this.contentEl = new Element(); }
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
        onLayoutReady: callback => { state.ready = callback; },
        getLeavesOfType: type => leaves.filter(leaf => leaf.type === type),
        getLeaf: where => {
            const leaf = {
                where,
                getViewState: () => ({ type: leaf.type }),
                setViewState: async ({ type }) => {
                    leaf.type = type;
                    if (type === viewType) {
                        state.view = state.build(leaf);
                        await state.view.onOpen();
                    }
                },
            };
            leaves.push(leaf);
            return leaf;
        },
        setActiveLeaf: leaf => { state.activeLeaf = leaf; },
        revealLeaf: async leaf => { state.activeLeaf = leaf; },
        openLinkText: async (...args) => { state.links.push(args); },
    };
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
                obsidian: { Plugin, ItemView, Modal, Notice },
                fs: { accessSync() {}, constants: { X_OK: 1 } },
                path,
                child_process: { execFile: (program, args, options, callback) => {
                    state.calls.push({ program, args: Array.from(args), options });
                    if (args[1] === "hygiene" && args[2] === "feedback") {
                        const item = state.active_memories.find(entry => entry.id === args[3]);
                        item.feedback[args[5]]++;
                        const demoted = item.feedback.misleading >= 2;
                        queueMicrotask(() => callback(null, JSON.stringify({ ok: true, id: item.id, ...item.feedback, demoted }), ""));
                        return;
                    }
                    if (args[1] === "proposals") {
                        state.proposals = args[2] === "approve-batch"
                            ? state.proposals.filter(item => item.tier !== "L1") : [];
                        state.counts.proposals = state.proposals.length;
                    }
                    const { counts, agents, exposure_by_agent, active_memories, proposals, captures,
                        lineage, generated_at, vault_status, emergency } = state;
                    const data = {
                        counts, agents, exposure_by_agent, active_memories, proposals, captures,
                        lineage, generated_at, vault_status, emergency,
                    };
                    queueMicrotask(() => callback(null, JSON.stringify(data), ""));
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
    await state.command.callback();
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
    root.click("采集待阅 (Captures)");
    root.click("打开原始来源");
    assert.deepEqual(state.links[0], [capture.source_path, "", "split"]);
    root.click("Agent 暴露面模拟器");
    assert.match(root.textContent, /引用级保护/);
    root.click("chatgpt");
    assert.match(root.textContent, /已拦截隐身/);
    root.click("仅引用保护");
    assert.doesNotMatch(root.textContent, /私有记忆/);
    root.click("超期预警 (Stale)");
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
    root.click("超期预警 (Stale)");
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
