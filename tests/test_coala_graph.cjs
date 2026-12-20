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

test("quaternion orbit crosses either pole and completes arbitrary full turns", async () => {
    const {identity, orbit, rotate, interpolateRotation} = await import("../web/graph-space.js");
    const vector = [19, 32, -40];
    for (const [dx, dy] of [[10, 0], [0, 10], [6, 8]]) {
        let rotation = identity;
        for (let i = 0; i < 72; i++) {
            rotation = orbit(rotation, dx, dy, 720);
            if (i === 35) assert.ok(Math.hypot(...rotate(rotation, vector).map((value, j) => value - vector[j])) > 25);
        }
        assert.ok(Math.hypot(...rotate(rotation, vector).map((value, j) => value - vector[j])) < 1e-9);
        assert.ok(Math.abs(Math.hypot(...rotation) - 1) < 1e-12);
        assert.deepEqual(rotate(interpolateRotation(identity, [0, 0, 0, -1], 0.5), vector), vector);
    }
});

test("perspective fit and interrupted cursor zoom preserve depth and pointer lock", async () => {
    const {identity, orbit, unrotate, project, fitDistance, zoomCamera} = await import("../web/graph-space.js");
    const [width, height, focal] = [900, 480, 540];
    const center = [35, -17, 41];
    const rotation = orbit(identity, 137, 314, 720);
    const point = local => unrotate(rotation, local).map((value, i) => value + center[i]);
    const points = [[-70, 80, -230], [100, 130, 150], [-44, 40, 210], [35, -40, -200]].map(point);
    const distance = fitDistance(points, center, rotation, focal, width, height);
    const camera = {center, rotation, distance};
    const projected = points.map(p => project(p, camera, focal, width, height));

    assert.ok(projected.every(p => p && p.x > 28 && p.y > 28 && p.x < width - 28 && p.y < height - 28));
    assert.ok(projected[2].scale > projected[0].scale);
    assert.equal(project(point([0, 0, distance]), camera, focal, width, height), null);

    const {x, y} = projected[1];
    let next = camera;
    for (const factor of [0.92, 0.83, 0.95]) {
        next = zoomCamera(next, distance * factor, x - width / 2, y - height / 2, focal);
        const p = project(points[1], next, focal, width, height);
        assert.ok(Math.hypot(p.x - x, p.y - y) < 1e-8);
    }
});

test("progressive expansion collapses unreachable descendants and keeps shared nodes", async () => {
    const {expandedGraph, bloomProgress} = await import("../web/graph-space.js");
    const [a, b, c, d] = ["A", "B", "C", "D"].map(key => ({key}));
    const link = (from, to) => ({from, to, type: "wikilink"});
    const ab = link("A", "B"), bd = link("B", "D"), cd = link("C", "D");
    const base = {nodes: [a, c], edges: []};
    const branches = new Map([
        ["A", {nodes: [a, b], edges: [ab]}],
        ["B", {nodes: [b, d], edges: [bd]}],
        ["C", {nodes: [c, d], edges: [cd, cd]}],
    ]);
    const open = expandedGraph(base, branches);
    assert.deepEqual(open.nodes, [a, c, b, d]);
    assert.deepEqual(Object.fromEntries(open.owners), {B: "A", D: "C"});
    assert.equal(open.edges.length, 3);
    branches.delete("A");
    assert.deepEqual(expandedGraph(base, branches), {nodes: [a, c, d], edges: [cd], owners: new Map([["D", "C"]])});
    branches.delete("C");
    assert.deepEqual(expandedGraph(base, branches).nodes, [a, c]);
    assert.deepEqual(expandedGraph(base, branches, b).nodes, [a, c, b, d]);
    assert.equal(bloomProgress(0), 0);
    assert.ok(bloomProgress(0.5) > 1);
    assert.equal(bloomProgress(1), 1);
});

test("octree forces separate nodes along depth and preserve pinned and focused positions", async () => {
    const {seedPosition, stepForces} = await import("../web/graph-space.js");
    const params = {repulsion: 2900, linkDistance: 115, gravity: 0.0042};
    const node = (x, y, z) => ({x, y, z, seed: [x, y, z], vx: 0, vy: 0, vz: 0});
    const front = node(0, 0, 10), back = node(0, 0, -10);
    stepForces([front, back], [], params, 1);
    assert.ok(front.z > 10 && back.z < -10);
    const fixed = {...node(40, 10, 200), pinned: true}, focus = node(60, 110, 210);
    const others = Array.from({length: 160}, (_, i) => node(...seedPosition({project: "fixture"}, i, 160)));
    for (let i = 0; i < 28; i++) {
        stepForces([fixed, focus, ...others], [{a: fixed, b: front}], params, 0.9, focus);
    }
    assert.deepEqual([fixed.x, fixed.y, fixed.z, focus.x, focus.y, focus.z], [40, 10, 200, 60, 110, 210]);
    assert.ok(others.every(n => [n.x, n.y, n.z].every(Number.isFinite)));
    assert.ok(others.some(n => Math.abs(n.z - n.seed[2]) > 1));
});

test("observatory sky has deterministic shells and responds to orbit and dolly", async () => {
    const {identity, observatoryStars, orbit, starProjection} = await import("../web/graph-space.js");
    const camera = {center: [0, 0, 0], rotation: identity, distance: 520};
    const stars = observatoryStars(60);
    assert.deepEqual(stars, observatoryStars(60));
    assert.deepEqual([...new Set(stars.map(star => star.shell))], [0, 1, 2]);
    const near = {point: [300, 150, -1550]}, far = {point: [300, 150, -8500]};
    const changed = {...camera, distance: 260};
    const movement = star => Math.abs(starProjection(star, changed, 900, 550).x
        - starProjection(star, camera, 900, 550).x);
    assert.ok(movement(near) > movement(far) * 4);
    const turned = {...camera, rotation: orbit(identity, 720, 0, 720)};
    assert.ok(Math.abs(starProjection(near, camera, 900, 550).x
        - starProjection(near, turned, 900, 550).x) < 1e-8);
});

test("photon follows the projected bend and honors different endpoint depths", async () => {
    const {photonPosition} = await import("../web/graph-space.js");
    const a = {x: 10, y: 0, depth: 100}, b = {x: 90, y: 0, depth: 300};
    const control = {x: 50, y: 36};
    assert.deepEqual(photonPosition(a, b, control, 0), {x: 10, y: 0});
    assert.deepEqual(photonPosition(a, b, control, 1), {x: 90, y: 0});
    assert.deepEqual(photonPosition(a, b, control, 0.5), {x: 70, y: 13.5});
});

test("solid star radii shrink 36% without losing perspective and lane widths stay fine", async () => {
    const {graphNodeRadius, graphEdgeWidth, NODE_RADIUS_FACTOR} = await import("../web/graph-space.js");
    assert.equal(NODE_RADIUS_FACTOR, 0.64);
    assert.equal(graphNodeRadius({layer: "memory", degree: 0}, 1, 1), 4.5 * 0.64);
    assert.equal(graphNodeRadius({layer: "entity", evidence_count: 64}, 1, 1), 21 * 0.64);
    assert.equal(graphNodeRadius({layer: "memory"}, 1, 0.01), 2.2 * 0.64);
    assert.equal(graphNodeRadius({layer: "entity"}, 1.8, 100), 37 * 0.64);
    assert.ok(graphNodeRadius({layer: "memory", degree: 9}, 1, 1.5)
        > graphNodeRadius({layer: "memory", degree: 9}, 1, 0.7));
    for (const [active, min, max] of [[false, 0.55, 0.85], [true, 1, 1.35]]) {
        assert.equal(graphEdgeWidth(0.01, 0.02, active), min);
        assert.equal(graphEdgeWidth(4, 20, active), max);
        assert.ok(graphEdgeWidth(0.8, 1.2, active) > min);
    }
});

test("light and dark graph palettes expose the same canvas and dossier colors at readable contrast", async () => {
    const {readFile} = require("node:fs/promises");
    const path = require("node:path");
    const css = await readFile(path.join(__dirname, "../web/styles.css"), "utf8");
    const tokens = body => Object.fromEntries([...body.matchAll(/(--[\w-]+):\s*([^;]+);/g)]
        .map(([, key, value]) => [key, value.trim()]));
    const [consoleLight, consoleDark] = [...css.matchAll(/^:root(?:\[data-theme="dark"\])? \{([^}]+)\}/gm)]
        .map(([, body]) => tokens(body));
    const [graphLight, graphDark] = [...css.matchAll(/(?:^|\n)(?::root\[data-theme="dark"\] )?\.graph-shell\[data-observatory\] \{([^}]+)\}/g)]
        .map(([, body]) => tokens(body));
    const light = {...consoleLight, ...graphLight};
    const dark = {...consoleLight, ...consoleDark, ...graphLight, ...graphDark};
    const resolve = (theme, key) => {
        const value = theme[key];
        const alias = value?.match(/^var\((--[\w-]+)\)$/);
        return alias ? resolve(theme, alias[1]) : value;
    };
    for (const shared of ["--bg", "--ink", "--surface", "--accent", "--line", "--muted"]) {
        assert.ok(!(shared in graphLight) && !(shared in graphDark), shared);
    }
    assert.match(graphDark["--graph-shell"], /var\(--bg\)/);
    assert.match(graphDark["--hud-glass"], /var\(--surface\)/);
    const luminance = hex => [1, 3, 5].map((index, channel) => {
        const value = parseInt(hex.slice(index, index + 2), 16) / 255;
        return [0.2126, 0.7152, 0.0722][channel]
            * (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
    }).reduce((sum, channel) => sum + channel, 0);
    assert.ok(luminance(light["--surface"]) > 0.85 && luminance(dark["--surface"]) < 0.08);
    const canvasKeys = Object.keys(light).filter(key => /^--graph-(node|edge|dust)-/.test(key));
    assert.equal(canvasKeys.length, 18);
    for (const key of [...canvasKeys, "--graph-reticle", "--graph-photon"]) {
        assert.ok(resolve(dark, key) && resolve(light, key) !== resolve(dark, key), key);
    }
    for (const theme of [light, dark]) {
        for (const foreground of ["--ink", "--muted", "--accent"]) {
            const values = [theme[foreground], theme["--surface"]].map(luminance);
            assert.ok((Math.max(...values) + 0.05) / (Math.min(...values) + 0.05) > 4.5, foreground);
        }
    }
});

test("lineage defaults to a linked node, keeps a deliberate isolated focus, and distinguishes scoping", async () => {
    const {lineageOverview, lineageBranches} = await import("../web/graph.js");
    const node = (key, layer = "memory") => ({key, title: key, layer});
    const nodes = [node("solo"), node("source", "evidence"), node("capture", "capture"), node("draft", "evidence"),
        node("old"), node("current"), node("entity", "entity")];
    const relation = (from, to, kind) => ({from, to, kind, label: kind});
    const lineage = {edges: [
        relation("source", "capture", "slice"), relation("capture", "draft", "refine"),
        relation("draft", "old", "archive"), relation("old", "current", "supersede"),
        relation("solo", "old", "cite"),
    ]};
    const view = {nodes, edges: [{type: "evidence", from: "current", to: "source"}]};
    const history = lineageOverview(lineage, view);
    assert.equal(history.focus, "old");
    assert.equal(history.edges.length, 4);
    assert.equal(history.linked.length, 5);
    assert.equal(history.counts.supersede, 1);
    assert.equal(history.counts.cite, 1);
    assert.equal(lineageBranches(history.edges, "old", 2, "in")[0].children[0].key, "capture");
    const solo = lineageOverview(lineage, view, {focus: "solo"});
    assert.equal(solo.focus, "solo");
    assert.equal(solo.scores.has("solo"), false);
    assert.equal(solo.hasOutsideMode, true);
    assert.equal(lineageOverview(lineage, view, {mode: "all"}).edges.length, 6);
    assert.deepEqual(lineageOverview(lineage, view, {mode: "versions"}).edges, [lineage.edges[3]]);
    const scoped = lineageOverview(lineage, {nodes: [node("draft", "evidence")], edges: []});
    assert.equal(scoped.focus, "draft");
    assert.equal(scoped.hasHidden, true);
    assert.equal(scoped.edges.length, 0);
    assert.equal(scoped.counts.archive, 1);
});

test("lineage examples rank real directional paths, de-duplicate anchors, and honor scope", async () => {
    const {lineageOverview, lineageExamples, lineageBranches} = await import("../web/graph.js");
    const node = (key, layer) => ({key, title: key, layer});
    const nodes = [node("source", "evidence"), node("capture", "capture"), node("proposal", "evidence"),
        node("alpha", "memory"), node("beta", "memory"), node("old", "memory"),
        node("solo", "memory"), node("peer", "memory"), node("entity", "entity")];
    const relation = (from, to, kind) => ({from, to, kind});
    const lineage = {edges: [
        relation("source", "capture", "slice"), relation("capture", "proposal", "refine"),
        relation("proposal", "alpha", "archive"), relation("alpha", "beta", "supersede"),
        relation("beta", "alpha", "derive"), // A cycle must stay finite.
        relation("old", "peer", "supersede"), relation("solo", "alpha", "cite"),
        relation("entity", "alpha", "evidence"),
    ]};
    const history = lineageOverview(lineage, {nodes, edges: []});
    const examples = lineageExamples(history);
    assert.deepEqual(examples.map(({node: {key}, count, depth}) => [key, count, depth]),
        [["beta", 5, 4], ["old", 2, 1]]);
    assert.equal(lineageBranches(history.edges, "beta", Infinity, "in")[0].children[0].key, "proposal");
    assert.deepEqual(lineageExamples(history, 1), [examples[0]]);
    const isolated = lineageOverview(lineage, {nodes: [nodes.find(n => n.key === "solo")], edges: []});
    assert.deepEqual(lineageExamples(isolated), []);
    const material = lineageOverview(lineage, {nodes: nodes.slice(0, 2), edges: []});
    assert.equal(lineageExamples(material)[0].count, 2);
});
