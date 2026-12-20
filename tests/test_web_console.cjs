const assert = require("node:assert/strict");
const {readFile} = require("node:fs/promises");
const {join} = require("node:path");
const {test} = require("node:test");
const web = join(__dirname, "..", "web");
const app = import("../web/app.js");
const graph = import("../web/graph.js");
const studio = import("../web/studio.js");

test("all console modules have unique navigation and route IDs", async () => {
    const {TABS} = await app;
    assert.deepEqual(new Set(TABS.map(([id]) => id)), new Set([
        "overview", "review", "health", "graph", "debugger", "conflicts", "exposure", "active", "timeline", "workboard",
        "dreaming",
    ]));
    for (const [, , label, alternate] of TABS) {
        assert.match(label, /\p{Script=Han}/u);
        assert.equal(alternate, undefined);
    }
});

test("the console shell uses Chinese navigation and accessible landmarks", async () => {
    const html = await readFile(join(web, "index.html"), "utf8");
    assert.match(html, /<html lang="zh-CN"/);
    assert.match(html, /<header[^>]*>[\s\S]*Agent Memory Hub[\s\S]*控制台 · 治理中心[\s\S]*<\/header>/);
    assert.match(html, /<nav id="navigation" aria-label="治理中心导航"/);
    assert.match(html, /<main id="view" tabindex="-1"/);
    assert.doesNotMatch(html, /id="locale"|Switch language|Governance Console/);
});

test("Chinese status and policy labels preserve API identifiers and unknown values", async () => {
    const {labelFor, apiErrorMessage} = await app;
    assert.equal(labelFor("status", "proposed"), "待审");
    assert.equal(labelFor("status", "active"), "已入库");
    assert.equal(labelFor("status", "rejected"), "已拒绝");
    assert.equal(labelFor("sensitivity", "project-public"), "项目内公开");
    assert.equal(labelFor("project", "my-project"), "my-project");
    assert.equal(labelFor("type", "future_type"), "future_type");
    assert.equal(labelFor("type", "constructor"), "constructor");
    assert.match(apiErrorMessage(403, "launch the console from its local CLI session"), /一次性链接/);
    assert.match(apiErrorMessage(409, "REVISION_CONFLICT: changed"), /磁盘上的版本已变化/);
    assert.match(apiErrorMessage(409, "draft saved; its risk tier or approval destination changed. Review and confirm again"),
        /草稿已保存.*重新确认/);
});

test("review filters intersect and support Unicode search and clearing", async () => {
    const {filterRows} = await app;
    const rows = [
        {id: "p1", title: "验证记录", tier: "L3", project: "demo"},
        {id: "p2", title: "验证说明", tier: "L1", project: "demo"},
        {id: "p3", title: "Different", tier: "L3", project: "other", summary: "VERIFY fixture"},
    ];
    assert.deepEqual(filterRows(rows, {search: " 验证 ", tier: "L3", project: "demo"}), [rows[0]]);
    assert.deepEqual(filterRows(rows, {search: "VeRiFy"}), [rows[2]]);
    assert.deepEqual(filterRows(rows, {search: "", tier: ""}), rows);
});

test("batch confirmation uses exact eligible IDs, visible titles and revisions", async () => {
    const {approvalEntries} = await app;
    const revision = "a".repeat(64);
    const rows = [
        {proposal_key: "p1", title: "First", revision, tier: "L1"},
        {proposal_key: "p2", title: "Second", revision, tier: "L3"},
        {proposal_key: "p3", title: "Other L1", revision, tier: "L1"},
    ];
    assert.deepEqual(approvalEntries(new Set(["p1"]), rows), [{id: "p1", title: "First", revision}]);
    assert.deepEqual(approvalEntries(new Set(["p1", "p2"]), rows), []);
    assert.deepEqual(approvalEntries(new Set(["missing"]), rows), []);
    assert.deepEqual(approvalEntries(new Set(["p1"]), [{...rows[0], revision: "stale"}]), []);
});

test("graph intersects color, type, project and sensitivity without dangling edges", async () => {
    const {filterGraph} = await graph;
    const nodes = [
        {key: "a", color_group: "core", project: "demo", sensitivity: "public"},
        {key: "b", color_group: "history", project: "demo", sensitivity: "public"},
        {key: "c", color_group: "core", project: "other", sensitivity: "public"},
        {key: "d", color_group: "core", project: "demo", sensitivity: "private"},
    ];
    const edges = [
        {from: "a", to: "b", type: "supersedes"},
        {from: "a", to: "b", type: "wikilink"},
        {from: "a", to: "c", type: "conflict"},
        {from: "a", to: "d", type: "evidence"},
    ];
    const filtered = filterGraph({nodes, edges}, {
        project: "demo", sensitivity: "public", colors: new Set(["core", "history"]), types: new Set(["supersedes"]),
    });
    assert.deepEqual(filtered, {nodes: nodes.slice(0, 2), edges: [edges[0]]});
    assert.deepEqual(filterGraph({nodes, edges}, {colors: new Set()}), {nodes: [], edges: []});
});

test("neighbor radius handles cycles and tree branches preserve direction", async () => {
    const {neighborhood, lineageBranches} = await graph;
    const edges = [{from: "a", to: "b"}, {from: "b", to: "c"}, {from: "c", to: "d"},
        {from: "c", to: "e"}, {from: "e", to: "b"}];
    assert.deepEqual([...neighborhood(edges, "a", 1)], [["a", 0], ["b", 1]]);
    assert.deepEqual([...neighborhood(edges, "a", 2)], [["a", 0], ["b", 1], ["c", 2], ["e", 2]]);
    assert.equal(neighborhood(edges, "a", 3).get("d"), 3);
    const result = lineageBranches(edges, "b", 2, "out");
    assert.equal(result[0].key, "c");
    assert.deepEqual(result[0].children.map(node => node.key), ["d", "e"]);
    assert.deepEqual(lineageBranches(edges, "b", 1, "in").map(node => node.key), ["a", "e"]);
});

test("line diff preserves shared suffix, unchanged text, and large input fallback", async () => {
    const {bodyDiff} = await studio;
    assert.deepEqual(bodyDiff("top\nold\nend", "top\nnew\nend"),
        [["ctx", "top"], ["del", "old"], ["add", "new"], ["ctx", "end"]]);
    assert.deepEqual(bodyDiff("", "insert"), [["add", "insert"]]);
    assert.deepEqual(bodyDiff("same", "same"), [["ctx", "same"]]);
    const a = Array.from({length: 510}, (_, i) => "old " + i).join("\n");
    const b = Array.from({length: 510}, (_, i) => "new " + i).join("\n");
    assert.equal(bodyDiff(a, b).length, 1020);
});

class FakeElement {
    constructor(tag) {
        this.tag = tag;
        this.children = [];
    }
    set innerHTML(value) { throw new Error("unexpected HTML injection: " + value); }
    set textContent(value) { this.children = value ? [{tag: "#text", textContent: value}] : []; }
    get textContent() { return this.children.map(child => child.textContent).join(""); }
    append(...children) { this.children.push(...children); }
}

function withDOM(check) {
    global.document = {
        createElement: tag => new FakeElement(tag),
        createTextNode: value => ({tag: "#text", textContent: value}),
    };
    try { check(); }
    finally { delete global.document; }
}

test("untrusted titles, Markdown and diffs use text nodes and safe links", async () => {
    const {el, previewMarkdown} = await app;
    const {diffView} = await studio;
    const {safeMarkupUrl} = await import("../web/markdown.js");
    withDOM(() => {
        const literal = '<img src=x onerror="throw 1">';
        assert.equal(el("h2", literal).textContent, literal);
        const preview = previewMarkdown("# " + literal + "\n" + "<script>alert(1)</script>\n- [click](javascript:alert(1))");
        assert.deepEqual(preview.children.map(item => item.tag), ["h3", "p", "ul"]);
        assert.equal(preview.children[0].textContent, literal);
        assert.equal(preview.children[1].textContent, "<script>alert(1)</script>");
        assert.equal(preview.children[2].children[0].textContent, "[click](javascript:alert(1))");
        assert.equal(diffView({el}, "", literal).children[0].textContent, "+ " + literal);
        const rich = previewMarkdown([
            "**Bold** *italic* `inline` [site](https://example.test/a) [file](file:///tmp/example.md)",
            "", "1. First", "   - Nested", "2. Second", "", "> **Quoted**", "",
            "```md", "<script>literal</script>", "## literal", "```",
        ].join("\n"));
        assert.deepEqual(rich.children.map(node => node.tag), ["p", "ol", "blockquote", "pre"]);
        const parts = rich.children[0].children.filter(node => node.tag !== "#text");
        assert.deepEqual(parts.map(node => node.tag), ["strong", "em", "code", "a", "a"]);
        assert.equal(parts[3].href, "https://example.test/a");
        assert.equal(parts[3].rel, "noopener noreferrer");
        assert.equal(parts[4].href, "file:///tmp/example.md");
        assert.deepEqual(rich.children[1].children.map(node => node.tag), ["li", "li"]);
        assert.equal(rich.children[1].children[0].children[1].tag, "ul");
        assert.equal(rich.children[3].textContent, "<script>literal</script>\n## literal");
        const nested = previewMarkdown("**Bold and *italic***");
        const strong = nested.children[0].children[0];
        assert.equal(strong.tag, "strong");
        assert.equal(strong.children[1].tag, "em");
        assert.equal(nested.textContent, "Bold and italic");
    });
    for (const url of ["javascript:alert(1)", "//example.test", "file://example.test/x", "data:text/html,<img>",
        "https://user:password@example.test", "https://example.test/\u0009"]) assert.equal(safeMarkupUrl(url), null);
    for (const file of ["app.js", "graph.js", "studio.js", "review.js", "markdown.js"]) {
        const content = await readFile(join(web, file), "utf8");
        assert.doesNotMatch(content, /\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b/);
    }
});

test("proposal types, queue progression, duplicate details, evidence, and diffs", async () => {
    const {el, labelFor, previewMarkdown} = await app;
    const {kindGuide, groupedProposals, nextProposal, queuePreview, sameContent, decisionCard,
        comparisonRefs, compareMemory} = await import("../web/review.js");
    const first = {path: "inbox/proposals/p1.md", title: "Review retry", type: "pitfall", tier: "L3",
        risk_reasons: ["governing_conflict"], approval_target: "wiki/pitfalls/p1.md",
        review_summary: "**Verify** [guide](https://example.test/guide).",
        evidence: [{title: "https://example.test/guide"}]};
    const second = {path: "inbox/proposals/p2.md", type: "future_type"};
    const third = {path: "inbox/proposals/p3.md", type: "pitfall"};
    const partition = groupedProposals([first, second, third]);
    assert.deepEqual([...partition], [["pitfall", [first, third]], ["future_type", [second]]]);
    assert.equal(nextProposal([...partition.values()].flat(), first.path), third.path);
    assert.equal(nextProposal([first, third], third.path), first.path);
    assert.equal(nextProposal([first], first.path), undefined);
    assert.equal(queuePreview(first), "Verify guide.");
    for (const kind of ["decision", "rule", "hard_rule", "project_rule", "fact", "profile", "preference",
        "pitfall", "procedural", "runbook", "knowledge_node"]) assert.notDeepEqual(kindGuide(kind), kindGuide("unknown"));
    assert.deepEqual(kindGuide("constructor"), kindGuide("unknown"));
    assert.equal(sameContent("one two", " one  \n two "), true);
    assert.equal(sameContent("one two", "one **two**"), false);
    const note = {title: first.title, sha256: "rev", markdown: "Full raw note",
        frontmatter: {type: "pitfall", applies_when: "On retry"},
        review: {summary: "**Verify** guide.", detail: " **Verify**   guide. ", source_refs: ["https://example.test/guide"],
            replacement_refs: ["earlier"], verification: "inferred"}};
    const peer = {id: "earlier", path: "wiki/nodes/earlier.md", title: "Earlier retry",
        frontmatter: {applies_when: "On startup"}, review: {detail: "Old guidance."}};
    first.similar = [peer];
    assert.deepEqual(comparisonRefs(first, note, {active_memories: [peer]}).map(item => item.reason), ["替换目标"]);
    withDOM(() => {
        const ui = {el, labelFor, markdown: previewMarkdown};
        const card = decisionCard(ui, first, note);
        assert.match(card.textContent, /On retry.*wiki\/pitfalls\/p1.md.*L3.*已有治理级规则/);
        assert.match(card.textContent, /与摘要内容一致/);
        assert.match(card.textContent, /请核对独立证据/);
        assert.equal(card.textContent.match(/https:\/\/example.test\/guide/g).length, 1);
        assert.equal(card.children.filter(child => child.tag === "details").length, 2);
        const comparison = compareMemory(ui, {reason: "替换目标"}, note, peer);
        assert.match(comparison.textContent, /现有记忆.*On startup.*本次候选.*On retry/);
        assert.match(comparison.textContent, /- 标题 · Earlier retry.*\+ 标题 · Review retry/);
    });
});

test("proposal comparisons render only the similar memories supplied by the API", async () => {
    const {el, previewMarkdown} = await app;
    const {comparisonRefs, compareMemory} = await import("../web/review.js");
    const proposal = {path: "inbox/proposals/finance.md", similar: []};
    const peer = {path: "wiki/preferences/agent.md", title: "Super-Agent routing"};
    const data = {active_memories: [peer], conflicts: []};
    assert.deepEqual(comparisonRefs(proposal, {}, data), []);
    assert.deepEqual(comparisonRefs({...proposal, similar: [peer]}, {}, data),
        [{...peer, reason: "相似记忆"}]);
    const pending = {path: "inbox/proposals/peer.md", title: "Pending peer", body: "Comparable text"};
    const missing = {path: "inbox/proposals/stale.md", title: "Stale peer"};
    const secret = {path: "inbox/proposals/secret.md", sensitivity: "secret"};
    const refs = comparisonRefs({...proposal, similar: [peer], similar_pending: [pending, missing, secret, proposal]},
        {}, {...data, proposals: [proposal, pending, secret], conflicts: [
            {items: [proposal, {...peer, status: "active"}]},
        ]});
    assert.deepEqual(refs.map(ref => ref.reason), ["冲突或重复", "相似待审候选"]);
    withDOM(() => {
        const button = label => el("button", label);
        const view = compareMemory({el, markdown: previewMarkdown, button}, refs[1], proposal, pending, () => {});
        assert.match(view.textContent, /相似待审候选.*打开此待审项.*另一条待审候选/);
    });
});

test("graph uses shared native control sizing and a dedicated playback row", async () => {
    const [css, graph] = await Promise.all(["styles.css", "graph.js"]
        .map(name => readFile(join(web, name), "utf8")));
    assert.match(css, /\.graph-shell\s*\{[^}]*--graph-control-height:\s*36px/);
    assert.match(css, /\.graph-control-row > \.field\s*\{[^}]*align-items:\s*center/);
    assert.match(css, /\.graph-control-row :is\(button, input, select\)\s*\{[^}]*height:\s*var\(--graph-control-height\)/);
    assert.match(graph, /input\("range", "0"\)/);
    assert.match(graph, /range\.setAttribute\("aria-valuetext",/);
    assert.match(graph, /playback\.append\([^;]*play,[^;]*speed\), range, progress, rewind\)/);
});

test("conflict review shortcut and filter states have accessible markup", async () => {
    const html = await readFile(join(web, "index.html"), "utf8");
    assert.match(html, /<button type="button" id="conflict-shortcut"[^>]*disabled>/);
    assert.match(html, /<span id="conflict-count" class="conflict-count"><\/span>/);
    const script = await readFile(join(web, "app.js"), "utf8");
    assert.match(script, /aria-label", "按冲突类型筛选"/);
    assert.match(script, /aria-pressed", String\(selected === type\)/);
});

test("suggestAppliesWhen extracts scenario clauses and falls back cleanly", async () => {
    const {pathToFileURL} = require("node:url");
    const review = await import(pathToFileURL(join(web, "review.js")));
    assert.equal(
        review.suggestAppliesWhen("DOCX 修复", "当 macOS 渲染中文出现空白或方框时，切换中文字体。"),
        "当 macOS 渲染中文出现空白或方框时，切换中文字体",
    );
    assert.match(review.suggestAppliesWhen("估值补充", "反推隐含经营假设"), /估值补充/);
});

test("DEN Studio requests scoped evidence and highlights the exact quote", async () => {
    const {evidenceDrawer} = await studio;
    const calls = [];
    const spanId = "span_one";
    const literal = "<script>raw source</script>";
    const attrs = new Map();
    class StudioElement extends FakeElement {
        constructor(tag, text = "") {
            super(tag);
            this.textContent = text;
            this.attributes = new Map();
            this.classList = {
                add: key => attrs.set(key, true),
                remove: key => attrs.delete(key),
            };
        }
        replaceChildren(...children) { this.children = children; }
        setAttribute(key, value) { this.attributes.set(key, value); }
        focus() { this.focused = true; }
    }
    const ui = {
        el: (tag, text) => new StudioElement(tag, text),
        button: (text, click) => Object.assign(new StudioElement("button", text), {click}),
        async api(route) {
            calls.push(route);
            if (route.startsWith("/api/den/card-evidence?")) {
                return {health: {verified: 1, contested: 1, stale_dirty: 1}, claims: [
                    {statement: "A claim", span_refs: [{span_id: spanId, title: "Source", locator: {page_no: 2}, pin_matches: true}]},
                ]};
            }
            return {title: "Source", locator: {page_no: 2, line_start: 10, line_end: 12},
                hash_valid: true, context: {before: "Before ", highlight: literal, after: " after"}};
        },
    };
    const drawer = evidenceDrawer(new StudioElement("div"), ui);
    await drawer.load("card & contract");
    assert.deepEqual(drawer.badges.children.slice(0, 3).map(node => node.title),
        ["已核验", "引文已变更", "冲突待审"]);
    assert.equal(drawer.panel.hidden, true);
    const opener = drawer.badges.children.at(-1);
    opener.click();
    await Promise.resolve();
    assert.equal(drawer.panel.hidden, false);
    assert.equal(drawer.panel.children[0].focused, true);
    assert.deepEqual(calls, ["/api/den/card-evidence?memory_id=card%20%26%20contract",
        "/api/den/span?span_id=span_one"]);
    const [, status, quote] = drawer.panel.children.at(-1).children;
    assert.match(status.textContent, /第 2 页 · 第 10–12 行/);
    assert.equal(quote.children[1].tag, "mark");
    assert.equal(quote.children[1].textContent, literal);
    drawer.panel.children[1].click();
    assert.equal(drawer.panel.hidden, true);
    assert.equal(opener.attributes.get("aria-expanded"), "false");
    assert.equal(opener.focused, true);
});

test("risk flags, graph controls and lineage use Chinese labels without software versions", async () => {
    const {labelFor} = await app;
    for (const risk of ["prompt_boundary", "possible_pii", "instruction_override", "approval_command",
        "permission_escalation", "possible_egress", "existing_risk_flags", "requires_human_approval",
        "rule", "external_source", "imperative_rule", "shell_command", "path_override", "governing_rule",
        "external_or_tainted", "personal_preference", "invalid_topic", "targeted_change", "cross_project"]) {
        assert.match(labelFor("risk", risk), /\p{Script=Han}/u, risk);
    }
    assert.equal(labelFor("risk", "unknown_risk"), "unknown_risk");
    for (const name of ["index.html", "app.js", "graph.js", "review.js", "studio.js"]) {
        const source = await readFile(join(web, name), "utf8");
        assert.doesNotMatch(source, /(?:engine|plugin|delivery)_version|\bv\d+\.\d+|\b\d+\.\d+\.\d+\b/i, name);
        if (name !== "graph.js") continue;
        assert.doesNotMatch(source, /\btGraph\b|ui\.t\b|Graph view|Lineage tree|Graph settings/);
        for (const label of ["图谱视图", "演进树", "语义关系", "核心记忆", "新版记忆", "回放进度"]) {
            assert.ok(source.includes(label), label);
        }
    }
});

test("project and historical tags navigate to filtered memory, debugger posts Unicode scope and explains blocks", async t => {
    class Element extends FakeElement {
        dataset = {};
        style = {};
        attributes = {};
        events = {};
        setAttribute(name, value) { this.attributes[name] = value; }
        addEventListener(name, fn) { this.events[name] = fn; }
        replaceChildren(...nodes) { this.children = nodes; }
        add(tag) { const child = new Element(tag); this.append(child); return child; }
        createTHead() { return this.add("thead"); }
        createTBody() { return this.add("tbody"); }
        insertRow() { return this.add("tr"); }
        insertCell() { return this.add("td"); }
        focus() {}
        all() { return [this, ...this.children.flatMap(node => node.all?.() ?? [])]; }
    }
    const elements = new Map();
    const get = id => {
        if (!elements.has(id)) elements.set(id, new Element("div"));
        return elements.get(id);
    };
    const snapshot = {
        agents: [{id: "codex"}], server: {sensitivities: ["public"], version: "1.2.0"},
        counts: {}, action_summary: {}, conflicts: [], emergency: {mode: "normal"}, overlay: {},
        diagnostics: {followup_reads_observed: false},
        project_registry: {auto_register: true, ignored_roots: ["/excluded"],
            projects: [{id: "信息安全", roots: ["/工作区"], active_count: 1, proposal_count: 2, confirmed_by: "user"},
                {id: "demo-service", roots: ["/demo-service"], active_count: 0, proposal_count: 0, confirmed_by: "auto:git-root"}],
            unregistered_projects: [{project: "安全架构", active_count: 1}]},
        telemetry: {pack_summary: {total_packs: 12, rules_blocked_count: 2, avg_content_bytes: null,
            pointer_packs_count: 4, receipt_capable_count: 3}},
        active_memories: ["信息安全", "安全架构"].map((project, i) =>
            ({id: "m" + i, title: "记忆" + i, project, path: "wiki/" + i, layer: "personal"})),
    };
    let submitted;
    const pack = {project: "信息安全", content: "安全", budget_tokens: 6000, recall_id: "rc_demo",
        engine_version: "1.2.0", plugin_version: "V1.2", action: "reload_required",
        filtered_items: [{id: "prop_x", section: "Hard Rules", reason: "pointer_limit"},
            {id: "prop_y", section: "Task Memory", reason: "unknown_reason"}]};
    const globals = {
        Node: Element, document: {createElement: tag => new Element(tag), getElementById: get, documentElement: get("html")},
        window: {addEventListener() {}, scrollTo() {}}, location: {hash: "#health"}, history: {replaceState() {}},
        fetch: async (url, options) => {
            if (url === "/api/bootstrap") return {ok: true, json: () => snapshot};
            assert.equal(url, "/api/simulate-pack");
            submitted = JSON.parse(options.body);
            return {ok: true, json: () => ({full: pack})};
        },
    };
    for (const [key, value] of Object.entries(globals)) {
        const original = global[key];
        t.after(() => { if (original === undefined) delete global[key]; else global[key] = original; });
        global[key] = value;
    }
    await import("../web/app.js?console-interaction");
    const view = get("view");
    const find = fn => view.all().find(fn);
    const click = text => find(node => node.tag === "button" && node.textContent === text).events.click();
    const health = () => get("navigation").all().find(node => node.dataset.tab === "health").events.click();
    assert.match(view.textContent, /已登记 2 个项目.*已开启.*已忽略目录 1 个/);
    assert.match(view.textContent, /已排除目录：\/excluded.*安全架构（1 条正式记忆）/);
    assert.match(view.textContent, /硬规则阻断次数.*支持回执签收包数122—43.*尚未观察到/);
    assert.equal(find(node => node.attributes.role === "region").tabIndex, 0);
    await click("信息安全");
    assert.match(view.textContent, /记忆0/);
    assert.doesNotMatch(view.textContent, /记忆1/);
    await health();
    await click("查看正式记忆");
    assert.match(view.textContent, /记忆1/);
    assert.doesNotMatch(view.textContent, /记忆0/);
    await health();
    await click("调试召回");
    const named = name => find(node => node.name === name);
    assert.equal(named("project").value, "信息安全");
    const list = find(node => node.tag === "datalist");
    assert.equal(named("project").attributes.list, list.id);
    assert.deepEqual(list.children.map(node => node.value), ["demo-service", "信息安全", "安全架构"]);
    for (const name of ["project", "cwd", "task_id"]) {
        const control = named(name);
        assert.ok(find(node => node.tag === "label" && node.children.includes(control)));
        assert.deepEqual([control.attributes.autocorrect, control.attributes.autocapitalize, control.attributes.spellcheck],
            ["off", "none", "false"]);
    }
    named("cwd").value = "/工作区";
    named("task").value = "检查规则";
    const submit = () => find(node => node.tag === "form").events.submit({preventDefault() {}});
    await submit();
    assert.equal(submitted.project, "信息安全");
    assert.equal(submitted.cwd, "/工作区");
    assert.match(find(node => node.attributes.role === "alert").textContent, /已阻断下发/);
    assert.match(view.textContent, /命中项目：信息安全.*UTF-8 字节 6 \/ 预算上限 6,000.*rc_demo/);
    assert.match(view.textContent, /摘要引用数量已达上限.*unknown_reason/);
    delete pack.action;
    pack.rules_incomplete_reasons = ["rule_unavailable", "rule_budget", "rule_count"];
    pack.content_bytes = 0;
    await submit();
    assert.match(view.textContent, /不可用的硬规则.*拒绝截断下发.*硬规则数量.*UTF-8 字节 0/);
    assert.doesNotMatch(view.textContent, /1\.2\.0|V1\.2|engine_version|plugin_version/);
    pack.rules_incomplete_reasons = [];
    pack.rules_incomplete = true;
    await submit();
    assert.equal(find(node => node.attributes.role === "alert").className, "banner error");
    pack.rules_incomplete = false;
    await submit();
    assert.equal(find(node => node.attributes.role === "alert"), undefined);
});
