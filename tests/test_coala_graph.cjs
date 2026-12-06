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
