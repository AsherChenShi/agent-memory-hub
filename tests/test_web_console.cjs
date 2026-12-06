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
    for (const [, , zh, en] of TABS) {
        assert.ok(zh);
        assert.ok(en);
    }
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

test("untrusted titles, Markdown and diffs are rendered through text nodes", async () => {
    const {el, previewMarkdown} = await app;
    const {diffView} = await studio;
    class FakeElement {
        constructor(tag) {
            this.tag = tag;
            this.children = [];
        }
        set innerHTML(value) { throw new Error("unexpected HTML injection: " + value); }
        append(...children) { this.children.push(...children); }
    }
    global.document = {createElement: tag => new FakeElement(tag), createTextNode: value => ({tag: "#text", value})};
    try {
        const literal = '<img src=x onerror="throw 1">';
        assert.equal(el("h2", literal).textContent, literal);
        const preview = previewMarkdown("# " + literal + "\n" + "<script>alert(1)</script>\n- [click](javascript:alert(1))");
        assert.deepEqual(preview.children.map(item => item.tag), ["h3", "p", "ul"]);
        assert.equal(preview.children[0].textContent, literal);
        assert.equal(preview.children[1].textContent, "<script>alert(1)</script>");
        assert.equal(preview.children[2].children[0].textContent, "[click](javascript:alert(1))");
        assert.equal(diffView({el}, "", literal).children[0].textContent, "+ " + literal);
    } finally {
        delete global.document;
    }
    for (const file of ["app.js", "graph.js", "studio.js"]) {
        const content = await readFile(join(web, file), "utf8");
        assert.doesNotMatch(content, /\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b/);
    }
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
