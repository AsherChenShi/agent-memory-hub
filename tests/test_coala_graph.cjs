const test = require("node:test");
const assert = require("node:assert/strict");

test("screen-space labels prioritize the focus and retain forced neighbors", async () => {
    const {graphLabels} = await import("../web/graph.js");
    const box = {x: 30, y: 20, r: 2, h: 18, w: 45};
    const labels = graphLabels([
        {...box, key: "low", priority: 0},
        {...box, key: "selected", priority: 3000, forced: true},
        {...box, key: "neighbor", priority: 2000, forced: true},
        {...box, key: "offscreen", x: 300, priority: 4000},
    ], 55, 22);
    assert.deepEqual(labels.map(label => label.key), ["neighbor", "selected"]);
    assert.ok(labels.every(label => label.x >= 0 && label.x + label.w <= 55));
});

test("semantic and formal layers preserve shared entity attribution and trim edges", async () => {
    const {filterGraph} = await import("../web/graph.js");
    const graph = {
        nodes: [{key: "note", layer: "memory", project: "one"},
            {key: "entity", layer: "entity", projects: ["one", "two"]},
            {key: "capture", layer: "capture", project: "one"}],
        edges: [{from: "note", to: "entity", type: "semantic", relation_type: "depends_on"},
            {from: "capture", to: "note", type: "wikilink"}],
    };
    assert.deepEqual(filterGraph(graph, {layer: "semantic", project: "one"}).edges, graph.edges.slice(0, 1));
    assert.deepEqual(filterGraph(graph, {layer: "memory", project: "one"}).nodes, graph.nodes.slice(0, 1));
    assert.equal(filterGraph(graph, {layer: "memory"}).edges.length, 0);
});
