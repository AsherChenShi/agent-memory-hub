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

test("semantic view keeps the directed topology and expands only selected evidence", async () => {
    const {filterGraph} = await import("../web/graph.js");
    const graph = {
        nodes: [{key: "note", layer: "memory", project: "one"},
            {key: "entity", layer: "entity", projects: ["one", "two"]},
            {key: "topic", layer: "entity", projects: ["one", "two"]},
            {key: "source", layer: "evidence", project: "one"},
            {key: "restricted", layer: "evidence", project: "two"}],
        edges: [
            {from: "entity", to: "topic", type: "semantic", relation_type: "belongs_to",
                evidence_keys: ["note", "source", "restricted"]},
            {from: "note", to: "entity", type: "semantic", relation_type: "depends_on"},
            {from: "entity", to: "source", type: "semantic", relation_type: "evidenced_by"},
            {from: "entity", to: "restricted", type: "semantic", relation_type: "evidenced_by"},
            {from: "source", to: "note", type: "wikilink"},
        ],
    };
    const options = {layer: "semantic", project: "one"};
    const initial = filterGraph(graph, options);
    assert.deepEqual(initial.nodes.map(node => node.key), ["entity", "topic"]);
    assert.deepEqual(initial.edges, graph.edges.slice(0, 1));
    const expanded = filterGraph(graph, {...options, focus: "entity"});
    assert.deepEqual(expanded.nodes.map(node => node.key), ["note", "entity", "topic", "source"]);
    assert.deepEqual(expanded.edges, graph.edges.slice(0, 3));
    assert.deepEqual(filterGraph(graph, {...options, focus: "topic"}).edges, graph.edges.slice(0, 1));
    assert.deepEqual(filterGraph(graph, {layer: "memory", project: "one"}).nodes, graph.nodes.slice(0, 1));
    assert.equal(filterGraph(graph, {layer: "memory"}).edges.length, 0);
});
