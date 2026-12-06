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

test("overview ranks scoped hubs and concept relations and caps the backbone", async () => {
    const {overviewGraph} = await import("../web/graph.js");
    const nodes = Array.from({length: 60}, (_, i) => ({key: String(i)}));
    nodes[58].color_group = "hub";
    nodes[59].layer = "entity";
    const edges = nodes.flatMap((a, i) => nodes.slice(i + 1).map(b => ({
        from: a.key, to: b.key, type: "wikilink",
    })));
    const concept = {from: "58", to: "59", type: "semantic", edge_layer: "concept", relation_type: "belongs_to"};
    const overview = overviewGraph({nodes, edges: [...edges, concept]});
    const visible = new Set(overview.nodes.map(node => node.key));
    assert.equal(visible.size, 20);
    assert.deepEqual(overview.nodes.slice(0, 2).map(node => node.key), ["58", "59"]);
    assert.ok(overview.edges.includes(concept));
    assert.equal(overview.edges.length, 19);
    assert.ok(overview.edges.every(edge => visible.has(edge.from) && visible.has(edge.to)));
    assert.deepEqual(overviewGraph({nodes: [], edges: []}), {nodes: [], edges: []});
});

test("focus isolates direct neighbors and the scoped cards supporting their predicates", async () => {
    const {filterGraph, focusGraph} = await import("../web/graph.js");
    const nodes = [
        {key: "mcp", layer: "entity", projects: ["one"]},
        {key: "security", layer: "entity", projects: ["one"]},
        {key: "other", layer: "entity", projects: ["one"]},
        {key: "card", layer: "memory", project: "one"},
        {key: "out-of-scope", layer: "memory", project: "two"},
        {key: "isolated", layer: "entity", projects: ["one"]},
    ];
    const belongs = {from: "mcp", to: "security", type: "semantic", relation_type: "belongs_to",
        evidence_keys: ["card", "out-of-scope"]};
    const depends = {from: "security", to: "other", type: "semantic", relation_type: "depends_on"};
    const outside = {from: "mcp", to: "isolated", type: "semantic", relation_type: "mitigates",
        evidence_keys: ["out-of-scope"]};
    const edges = [belongs, depends, outside];
    const scoped = filterGraph({nodes, edges}, {layer: "semantic", project: "one", includeContext: true});
    const initial = focusGraph(scoped, "mcp");
    assert.deepEqual(initial.nodes.map(node => node.key), ["mcp", "security", "card"]);
    assert.deepEqual(initial.edges, [belongs,
        {from: "mcp", to: "card", type: "evidence", relation_type: "evidenced_by"}]);
    const drill = focusGraph(scoped, "security");
    assert.ok(drill.edges.includes(depends));
    assert.ok(drill.nodes.some(node => node.key === "other"));
    const card = focusGraph(scoped, "card");
    assert.deepEqual(card.nodes, initial.nodes);
    assert.deepEqual(card.edges.map(edge => [edge.from, edge.to]),
        [["mcp", "security"], ["mcp", "card"], ["security", "card"]]);
    assert.deepEqual(focusGraph(scoped, "mcp", false).nodes.map(node => node.key), ["mcp", "security"]);
    assert.deepEqual(focusGraph(scoped, "isolated").edges, []);
    assert.deepEqual(focusGraph(scoped, "out-of-scope"), {nodes: [], edges: []});
    assert.deepEqual(edges, [belongs, depends, outside]);
});

test("playback preserves partial progress through pause and immediate speed changes", async () => {
    const {GraphPlayback, PLAYBACK_SPEEDS, DEFAULT_PLAYBACK_SPEED} = await import("../web/graph.js");
    assert.deepEqual(PLAYBACK_SPEEDS, [0.25, 0.5, 1, 2]);
    assert.equal(DEFAULT_PLAYBACK_SPEED, 0.5);
    for (const speed of PLAYBACK_SPEEDS) {
        const playback = new GraphPlayback(80, speed);
        playback.play(100);
        playback.tick(100 + 360 / speed - 1);
        assert.equal(playback.count, 0);
        playback.tick(100 + 360 / speed);
        assert.equal(playback.count, 3);
    }
    const playback = new GraphPlayback(10);
    playback.play(0);
    playback.setSpeed(2, 360);
    playback.tick(449);
    assert.equal(playback.step, 0);
    playback.tick(450);
    assert.equal(playback.step, 1);
    playback.pause(540);
    playback.tick(1000);
    assert.equal(playback.step, 1);
    playback.play(1000);
    playback.tick(1090);
    assert.equal(playback.step, 2);
    playback.seek(9);
    assert.equal(playback.playing, false);
    playback.play(1200);
    playback.tick(1380);
    assert.equal(playback.step, 10);
    assert.equal(playback.playing, false);
    playback.play(1500);
    assert.equal(playback.step, 0);
    playback.seek(-10);
    assert.equal(playback.step, 0);
    const empty = new GraphPlayback(0);
    empty.play(0);
    assert.equal(empty.playing, false);
});

test("focused labels reserve node hit areas and center relation captions when space allows", async () => {
    const {graphLabels} = await import("../web/graph.js");
    const edge = {key: "predicate", x: 100, y: 40, r: 0, h: 20, w: 60, priority: 500, anchored: true};
    const [centered] = graphLabels([edge], 200, 80);
    assert.deepEqual([centered.x, centered.y], [70, 30]);
    const [adjusted] = graphLabels([edge], 200, 80, [{x: 83, y: 31, w: 17, h: 17}]);
    assert.ok(adjusted.x >= 100 || adjusted.x + adjusted.w <= 83
        || adjusted.y >= 48 || adjusted.y + adjusted.h <= 31);
});
